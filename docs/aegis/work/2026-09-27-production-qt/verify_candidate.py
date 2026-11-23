"""Read-only source input verification; all records go into a temporary database."""
from pathlib import Path
import hashlib
import json
import os
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
EVIDENCE = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).parent / 'evidence'
EVIDENCE.mkdir(exist_ok=True)
os.environ['FIVECOLOR_DIAGNOSTIC_DIR'] = str(EVIDENCE / 'diagnostics')
from PySide6.QtWidgets import QApplication
from qt_components import STYLE
from qt_workbench import ProductionWindow
from production_store import ProductionStore
from production_migration import preview_record, import_preview


def pump(app, predicate, timeout=25):
    start = time.perf_counter()
    while not predicate() and time.perf_counter() - start < timeout:
        app.processEvents()
        time.sleep(.01)
    app.processEvents()
    assert predicate()


def main():
    archive = Path(r'G:\Personal documents\code\光谱重建\归档_20260927_115501')
    source = archive / 'review_20260922/session_import/真实记录副本_备份验收.json'
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    output = {'source_sha256': before, 'qt_scale_factor': os.environ.get('QT_SCALE_FACTOR', '1'),
              'scope': 'local process / simulated layout sizes, not physical monitor DPI verification'}
    app = QApplication([])
    app.setStyleSheet(STYLE)
    with tempfile.TemporaryDirectory() as folder:
        store = ProductionStore(Path(folder) / 'records.sqlite3')
        start = time.perf_counter()
        preview = preview_record(source, store)
        output['preview_seconds'] = time.perf_counter() - start
        assert not preview['conflicts'], preview['conflicts']
        start = time.perf_counter()
        output['import'] = import_preview(store, preview)
        output['import_seconds'] = time.perf_counter() - start
        tasks = store.list_tasks()
        identity = tasks[0]['id']
        window = ProductionWindow(store)
        window.show()
        window.open_task(identity)
        pump(app, lambda: not window.runner.workers)
        window.load_group(3)
        app.processEvents()
        output['task_count'] = len(tasks)
        output['group_count'] = len(window.batch.groups)
        output['record_count'] = len(store.records(identity))
        scale = output['qt_scale_factor']
        for width, height in ((1300, 820), (1000, 640), (900, 450)):
            window.resize(width, height)
            for _ in range(12):
                app.processEvents()
                time.sleep(.01)
            for widget in (window.save_button, window.confirm_button, window.group_combo):
                assert window.rect().contains(widget.mapTo(window, widget.rect().bottomRight()))
            window.grab().save(str(EVIDENCE / f'production_{width}x{height}_scale{scale}.png'))
        window.resize(1300, 820)
        window.tabs.setCurrentIndex(1)
        app.processEvents()
        window.grab().save(str(EVIDENCE / f'history_scale{scale}.png'))
        window.tabs.setCurrentIndex(2)
        app.processEvents()
        window.grab().save(str(EVIDENCE / f'engineering_scale{scale}.png'))
        window.tabs.setCurrentIndex(0)
        timings = []
        ids = [group.number for group in window.batch.groups]
        for repeat in range(3):
            for identity_group in ids:
                start = time.perf_counter()
                window.load_group(identity_group)
                app.processEvents()
                timings.append((time.perf_counter() - start) * 1000)
        timings.sort()
        output['group_switch_p95_ms'] = timings[int(len(timings) * .95)]
        output['group_switch_max_ms'] = max(timings)
        output['group_switch_definition'] = 'load_group including draw event processing; imported record fixture'
        window.close()
        app.processEvents()
        backup = store.backup(Path(folder) / 'backup.sqlite3')
        assert len(ProductionStore(backup).list_tasks()) == len(tasks)
    output['source_unchanged'] = hashlib.sha256(source.read_bytes()).hexdigest() == before
    assert output['source_unchanged']
    (EVIDENCE / f'local_verification_scale{output["qt_scale_factor"]}.json').write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(output, ensure_ascii=False))


if __name__ == '__main__':
    main()
