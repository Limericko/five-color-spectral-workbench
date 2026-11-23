"""Backup restore is a new local database, not a destructive replace."""
import hashlib
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from production_backup import restore_copy
from production_paths import configured_database, select_database, default_database
from production_store import ProductionStore


def test_restore_validated_copy_preserves_both_originals_and_switches_on_restart(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.delenv('FIVECOLOR_PRODUCTION_DB', raising=False)
    original = ProductionStore()
    original.create_task(dict(device='NEWER'))
    older = ProductionStore(tmp_path / 'source.sqlite3')
    older.create_task(dict(device='OLDER'))
    source = older.backup(tmp_path / 'backup.sqlite3')
    hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (original.path, source)}
    result = restore_copy(source)
    restored = Path(result['path'])
    assert result['tasks'] == 1
    assert restored != original.path and restored != source
    assert configured_database() == restored
    assert ProductionStore(restored).list_tasks()[0]['device'] == 'OLDER'
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in hashes} == hashes
    assert not list(restored.parent.glob('*.tmp'))


def test_restore_rejects_corrupt_blob_without_switching_or_publishing(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    source = ProductionStore(tmp_path / 'bad.sqlite3')
    with source._connection(write=True) as db:
        db.execute('INSERT INTO blobs VALUES(?,?)', ('invalid', b'not zlib'))
    folder = tmp_path / 'destination'
    with pytest.raises(Exception):
        restore_copy(source.path, destination_folder=folder, select=False)
    assert not list(folder.iterdir())
    assert not (default_database().parent / 'active_database.json').exists()


def test_restore_rejects_unrelated_sqlite_and_future_schema(tmp_path):
    path = tmp_path / 'unrelated.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE x(a)')
    with pytest.raises(ValueError, match='版本'):
        restore_copy(path, destination_folder=tmp_path / 'dest', select=False)
    source = ProductionStore(tmp_path / 'future.sqlite3')
    with source._connection(write=True) as db:
        db.execute('PRAGMA user_version=99')
    with pytest.raises(ValueError, match='版本'):
        restore_copy(source.path, destination_folder=tmp_path / 'dest', select=False)


def test_selected_database_must_be_local_existing_file(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    path = tmp_path / 'external.sqlite3'
    ProductionStore(path)
    with pytest.raises(ValueError, match='本机'):
        select_database(path)
