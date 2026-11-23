"""Startup paths kept free of numerical and GUI imports."""
import os
import json
from pathlib import Path


def default_database():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'FiveColorProduction' / 'records.sqlite3'


def configured_database():
    if os.environ.get('FIVECOLOR_PRODUCTION_DB'):
        return Path(os.environ['FIVECOLOR_PRODUCTION_DB'])
    pointer = default_database().parent / 'active_database.json'
    if pointer.is_file():
        value = json.loads(pointer.read_text(encoding='utf-8'))
        path = Path(value['path']).resolve()
        if path.parent != default_database().parent.resolve() or not path.is_file():
            raise ValueError('所选本机记录库不存在；请检查active_database.json，原库未覆盖。')
        return path
    return default_database()


def select_database(path):
    import tempfile
    target = Path(path).resolve()
    folder = default_database().parent.resolve()
    if target.parent != folder or not target.is_file():
        raise ValueError('只能切换到本机记录目录中的已验证数据库。')
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=folder, delete=False,
                                      prefix='.database_', suffix='.tmp') as handle:
        temporary = Path(handle.name)
        json.dump(dict(path=str(target)), handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(temporary, folder / 'active_database.json')
    finally:
        temporary.unlink(missing_ok=True)
