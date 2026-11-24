"""Validate a closed backup into a new local copy, never replace the current store."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid
import zlib
from contextlib import closing
from datetime import datetime

from production_paths import default_database, select_database
from production_store import DB_VERSION, ProductionStore


def publish_copy(temporary, destination):
    """Atomically publish a closed file only while the destination name is free."""
    if os.name == 'nt':
        temporary.rename(destination)
    else:
        os.link(temporary, destination)


def validate_copy(db):
    if db.execute('PRAGMA user_version').fetchone()[0] != DB_VERSION:
        raise ValueError('备份版本不兼容。')
    tables = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"
    columns = 'SELECT name,type,"notnull",pk FROM pragma_table_info(?)'
    present = {row[0] for row in db.execute(tables)}
    with closing(sqlite3.connect(':memory:')) as schema:
        ProductionStore._create_schema(schema)
        for (name,) in schema.execute(tables):
            if name in ('acquisition_sources', 'task_chassis') and name not in present:
                continue  # Older v1 stores predate these additive tables.
            if name not in present or not set(schema.execute(columns, (name,))) <= set(db.execute(columns, (name,))):
                raise ValueError(f'备份数据库表结构不完整：{name}')
    if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
        raise ValueError('备份数据库结构损坏。')
    if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise ValueError('备份存在缺失记录关联。')
    spectra, references = set(), set()

    def collect_reference(node):
        if set(node) == {'spectrum_blob'}:
            references.add(node['spectrum_blob'])
        return node

    for digest, data in db.execute('SELECT hash,data FROM blobs'):
        raw = zlib.decompress(data)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('备份光谱校验失败。')
        root = json.loads(raw, object_hook=collect_reference)
        if isinstance(root, dict) and root.get('type') == 'Spectrum':
            spectra.add(digest)
    if not references <= spectra:
        raise ValueError('备份缺少引用的光谱数据。')


def restore_copy(source, *, destination_folder=None, select=True):
    source = Path(source).resolve()
    if not source.is_file():
        raise ValueError('记录库备份不存在。')
    folder = Path(destination_folder) if destination_folder else default_database().parent
    folder.mkdir(parents=True, exist_ok=True)
    name = f'restored_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex}.sqlite3'
    destination = folder / name
    temporary = folder / ('.' + name + '.tmp')
    original = sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=2)
    target = None
    try:
        target = sqlite3.connect(str(temporary))
        original.backup(target)
        validate_copy(target)
        count = target.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]
        target.close()
        target = None
        publish_copy(temporary, destination)
        if select:
            try:
                select_database(destination)
            except Exception:
                destination.unlink()
                raise
        return dict(path=str(destination), tasks=count)
    finally:
        if target is not None:
            target.close()
        original.close()
        temporary.unlink(missing_ok=True)
