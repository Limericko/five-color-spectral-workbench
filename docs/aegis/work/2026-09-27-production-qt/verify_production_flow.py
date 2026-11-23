"""Synthetic full device flow through the actual Qt commands, no live user store."""
from pathlib import Path
import json
import os
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
from PySide6.QtWidgets import QApplication, QMessageBox, QFileDialog
from qt_components import STYLE
from qt_workbench import ProductionWindow
from production_store import ProductionStore
from production_self_check import synthetic_batch
from calibration_groups import GROUP_CHANNELS
import group_optimization as opt

EVIDENCE = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).parent / 'evidence'
EVIDENCE.mkdir(parents=True, exist_ok=True)
os.environ['FIVECOLOR_DIAGNOSTIC_DIR'] = str(EVIDENCE / 'diagnostics')


def pump(app, predicate, timeout=50):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    app.processEvents()
    assert predicate()


def main():
    app = QApplication([])
    app.setStyleSheet(STYLE)
    QMessageBox.question = lambda *args, **kwargs: QMessageBox.StandardButton.Yes
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        sample = synthetic_batch()
        standard = folder / 'standard.csv'
        standard.write_text('波长,Intensity (W/nm)\n' + '\n'.join(
            f'{x},{y}' for x, y in zip(sample.standard.wavelengths, sample.standard.intensities)),
            encoding='utf-8')
        measured = folder / 'measured.csv'
        measured.write_bytes(standard.read_bytes())
        store = ProductionStore(folder / 'db.sqlite3')
        task = store.create_task(dict(device='DEMO-001', product='五色光源', work_order='本机合成流程验收'))
        window = ProductionWindow(store)
        window.show()
        window.open_task(task['id'])
        pump(app, lambda: not window.runner.workers)
        prep = window.preparation
        prep.standard_file.set_value(standard)
        prep.anchor_file.set_value(measured)
        for key, alias, _, _ in GROUP_CHANNELS:
            curve = dict(sample.curves)[key]
            file = folder / (alias + '.csv')
            file.write_text('单位,' + ','.join('W/nm' for _ in curve.column_levels) + '\n'
                + 'nm,' + ','.join(f'PWM={n}' for n in curve.column_levels) + '\n' +
                '\n'.join(str(x) + ',' + ','.join(str(s.intensities[index]) for s in curve.spectra)
                          for index, x in enumerate(curve.spectra[0].wavelengths)), encoding='utf-8')
            prep.calibration[key][0].set_value(file)
        prep.levels.set_values(sample.anchor_levels)
        method = opt.OPTIMIZED if '--free-orange' in sys.argv[2:] else opt.FIXED_A
        prep.method.setCurrentIndex(prep.method.findData(method))
        prep.confirm.setChecked(True)
        start = time.perf_counter()
        prep.request_generate()
        pump(app, lambda: not window.runner.workers)
        assert window.batch is not None, window.status.text()
        generation_seconds = time.perf_counter() - start
        assert window.batch.optimization.method == method
        for group in window.batch.groups:
            window.load_group(group.number)
            window.file.set_value(measured)
            # This script tests record/confirmation mechanics using a synthetic
            # repeated spectrum, not physical light prediction accuracy.
            window.levels.set_values(sample.anchor_levels)
            window.save_measurement()
            pump(app, lambda: not window.runner.workers)
            assert '失败' not in window.status.text(), window.status.text()
            pump(app, lambda: window.confirm_button.isEnabled())
            window.confirm_next()
        assert all(row['status'] == '已确认' for row in store.summaries(task['id']))
        window.complete()
        assert store.get_task(task['id'])['status'] == '已完成'
        window.load_group(3)
        window.resize(1300, 820)
        app.processEvents()
        window.grab().save(str(EVIDENCE / 'production_complete_demo.png'))
        QFileDialog.getExistingDirectory = lambda *args, **kwargs: str(folder / 'reports')
        window.export_report()
        pump(app, lambda: not window.runner.workers)
        report = store.reports(task['id'])[0]
        assert report['state'] == '已生成', report
        template = store.save_template_draft('合成验收模板', __import__('production_service').template_for(window.batch))
        store.publish_template(template)
        next_task = store.create_task(dict(device='DEMO-002'), template)
        window.open_task(next_task['id'])
        pump(app, lambda: not window.runner.workers)
        assert window.batch is None
        assert prep.levels.values() == ('',) * 5
        assert prep.anchor_file.path.text() == ''
        assert all(not file.path.text() for file, _ in prep.calibration.values())
        window.close()
        app.processEvents()
        result = dict(synthetic=True, generated_method=method,
                      groups=11, saved_measurements=11, confirmed=11,
                      generation_seconds=generation_seconds, final_report=True,
                      next_device_cleared=True, template_published=True,
                      limits='synthetic spectrum repeated intentionally; not optical accuracy validation')
    (EVIDENCE / 'full_production_flow.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
