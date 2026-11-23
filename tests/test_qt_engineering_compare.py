"""Exercise engineering comparisons through Qt signals, workers and PNG output."""
import time
from threading import Event

import numpy as np
from PIL import Image
import pytest
from PySide6.QtWidgets import QApplication, QFileDialog

import spectral_core
from qt_batch_compare import BatchComparisonDialog
from qt_engineering import AnalysisDialog, CalibrationDialog


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def spectra(tmp_path, monkeypatch):
    monkeypatch.setenv('FIVECOLOR_DIAGNOSTIC_DIR', str(tmp_path))
    wave = np.arange(390, 701)
    sources = np.exp(-((wave[:, None] - [410, 465, 530, 585, 640]) / 28) ** 2)
    target = sources @ [.15, .25, .35, .45, .55]
    paths = [tmp_path / name for name in ('standard.csv', 'basis.csv', 'mix.csv')]
    mix = sources @ [.35, .42, .50, .40, .36]
    for path, values, header in zip(paths, (target, sources, mix),
                                    ('Intensity', 'violet,blue,green,orange,red', 'Intensity')):
        np.savetxt(path, np.column_stack((wave, values)), delimiter=',',
                   header='nm,' + header, comments='')
    return paths


def finish(app, dialog):
    deadline = time.monotonic() + 10
    while dialog.runner.workers and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert not dialog.runner.workers


def legend(dialog):
    handle = dialog.plot.canvas.legend
    return [] if handle is None else [text.get_text() for text in handle.get_texts()]


def check_export(dialog, path, monkeypatch):
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *args: (str(path), 'PNG'))
    assert dialog.plot.image_button.isEnabled()
    limits = dialog.plot.canvas._view()
    dialog.plot.image_button.click()
    assert dialog.plot.canvas._view() == limits
    with Image.open(path) as image:
        assert image.format == 'PNG'
        rgb = np.asarray(image.convert('RGB'), dtype=int)
        for line in dialog.plot.canvas.axis.lines:
            if len(line.get_xdata()) and line.get_visible():
                color = bytes.fromhex(line.get_color()[1:])
                assert np.any(np.max(np.abs(rgb - list(color)), axis=2) < 12)


def test_solve_validate_and_retry_same_paths(app, spectra, tmp_path, monkeypatch):
    standard, basis, measured = spectra
    dialog = AnalysisDialog()
    dialog.standard.set_value(standard)
    dialog.sources.set_value(basis)
    dialog.measured.set_value(measured)
    dialog.solve_button.click()
    finish(app, dialog)
    assert legend(dialog) == ['标准', '理论重建']
    assert dialog.status.text().split('    ')[0].split('  ') == [
        '红光 0.5500', '橙光 0.4500', '绿光 0.3500', '蓝光 0.2500', '紫光 0.1500']
    assert '实测' not in dialog.plot.caption.text()
    check_export(dialog, tmp_path / 'theory.png', monkeypatch)
    dialog.compare_button.click()
    finish(app, dialog)
    assert set(legend(dialog)) == {'标准', '理论重建', '实测'}
    theory = next(a for a in dialog.plot.visibility.menu().actions() if a.text() == '理论重建')
    theory.trigger()
    assert legend(dialog) == ['标准', '实测']
    theory.trigger()
    for line, values in zip(dialog.plot.canvas._series, (dialog.validation.target,
                            dialog.validation.measured, dialog.validation.theoretical), strict=True):
        np.testing.assert_array_equal(line.get_xdata(), dialog.validation.wavelengths)
        np.testing.assert_array_equal(line.get_ydata(), values)
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: str(tmp_path))
    dialog.export_button.click()
    finish(app, dialog)
    bundle, = tmp_path.glob('五色光源重建结果_*')
    assert '导出完成' in (bundle / '导出状态.txt').read_text(encoding='utf-8')
    assert (bundle / '配比报告.pdf').stat().st_size > 0
    assert (bundle / '光谱重建与残差.png').stat().st_size > 0
    measured.write_text('invalid', encoding='utf-8')
    dialog.compare_button.click()
    finish(app, dialog)
    assert dialog.validation is None
    assert dialog.result is not None
    assert '实测' not in legend(dialog)
    basis.write_text('invalid', encoding='utf-8')
    dialog.solve_button.click()
    finish(app, dialog)
    assert dialog.result is None and dialog.validation is None
    assert not legend(dialog)
    assert not dialog.export_button.isEnabled() and not dialog.plot.image_button.isEnabled()
    dialog.close()


def test_calibration_plot_and_selector_use_operator_order(app, tmp_path):
    from test_group_transfer import make_batch, setup_curves

    curves = setup_curves(tmp_path)
    dialog = CalibrationDialog(make_batch(curves))
    assert legend(dialog) == ['R PWM 105', 'A PWM 173', 'G PWM 153', 'B PWM 18', 'UV PWM 8']
    keys = ['red', 'orange', 'green', 'blue', 'violet']
    for line, key, level in zip(dialog.canvas._series, keys, [105, 173, 153, 18, 8], strict=True):
        curve = curves[key]
        np.testing.assert_array_equal(line.get_ydata(), curve.spectra[curve.column_levels.index(level)].intensities)
    dialog.mode.setCurrentIndex(1)
    assert [dialog.selector.itemData(i) for i in range(dialog.selector.count())] == keys
    for i, key in enumerate(keys):
        dialog.selector.setCurrentIndex(i)
        np.testing.assert_array_equal(dialog.canvas._series[0].get_ydata(), curves[key].spectra[0].intensities)
    dialog.close()


def test_measurement_only_png_then_invalid_retry(app, spectra, tmp_path, monkeypatch):
    standard, _, measured = spectra
    dialog = AnalysisDialog()
    dialog.standard.set_value(standard)
    dialog.measured.set_value(measured)
    dialog.compare_button.click()
    finish(app, dialog)
    assert dialog.result is None and dialog.validation is not None
    assert legend(dialog) == ['标准', '实测']
    standard_curve, measured_curve = dialog.plot.visibility.menu().actions()
    standard_curve.trigger()
    assert legend(dialog) == ['实测']
    measured_curve.trigger()
    assert not legend(dialog) and not dialog.plot.image_button.isEnabled()
    assert dialog.plot.visibility.isEnabled()
    measured_curve.trigger()
    check_export(dialog, tmp_path / 'measured.png', monkeypatch)
    measured.unlink()
    dialog.compare_button.click()
    finish(app, dialog)
    assert dialog.validation is None and not legend(dialog)
    assert not dialog.plot.image_button.isEnabled()
    dialog.close()


def test_batch_names_png_and_failed_retry(app, spectra, tmp_path, monkeypatch):
    standard, basis, measured = spectra
    dialog = BatchComparisonDialog()
    dialog.reference.set_value(standard)
    dialog.add_paths([measured, basis])
    dialog.table.item(0, 0).setText('灯组 A')
    dialog.table.item(1, 1).setText('1')
    dialog.mode.setCurrentIndex(1)
    dialog.run.click()
    finish(app, dialog)
    assert legend(dialog) == ['参考 · standard', '灯组 A  ' + dialog.table.item(0, 2).text(),
                              'basis  ' + dialog.table.item(1, 2).text()]
    assert 0 < float(dialog.table.item(0, 2).text()[:-1]) < 100
    dialog.plot.visibility.menu().actions()[1].trigger()
    assert len(legend(dialog)) == 2
    check_export(dialog, tmp_path / 'batches.png', monkeypatch)
    dialog.plot.lock.setChecked(True)
    dialog.plot.canvas.axis.set_xlim(450, 600)
    dialog.point.setValue(150)
    dialog.mode.setCurrentIndex(0)
    dialog.run.click()
    finish(app, dialog)
    assert dialog.plot.canvas.axis.get_xlim() == (450, 600)
    assert dialog.plot.canvas.axis.get_ylabel() == '对齐后强度'
    assert not dialog.plot.visibility.menu().actions()[1].isChecked()
    measured.unlink()
    dialog.run.click()
    finish(app, dialog)
    assert '灯组 A' in dialog.status.text()
    assert all(not dialog.table.item(row, 2).text() for row in range(2))
    assert not legend(dialog) and not dialog.plot.image_button.isEnabled()
    dialog.close()


def test_batch_edit_while_comparing(app, spectra, monkeypatch):
    standard, _, measured = spectra
    dialog = BatchComparisonDialog()
    dialog.reference.set_value(standard)
    dialog.add_paths([measured])
    gate = Event()
    from production_service import compare_batches

    def delayed(*args):
        assert gate.wait(5)
        return compare_batches(*args)

    monkeypatch.setattr('qt_batch_compare.compare_batches', delayed)
    dialog.run.click()
    dialog.table.item(0, 0).setText('改名')
    gate.set()
    finish(app, dialog)
    assert dialog.run.isEnabled()
    assert not dialog.table.item(0, 2).text() and not dialog.status.text()
    assert not legend(dialog) and not dialog.plot.image_button.isEnabled()
    dialog.close()


@pytest.mark.parametrize('fail', [False, True])
def test_obsolete_worker_leaves_current_inputs_alone(app, spectra, monkeypatch, fail):
    standard, _, measured = spectra
    dialog = AnalysisDialog()
    dialog.standard.set_value(standard)
    dialog.measured.set_value(measured)
    gate = Event()
    original = spectral_core.validate_measured_spectrum

    def delayed(*args, **kwargs):
        assert gate.wait(5)
        if fail:
            raise ValueError('obsolete error')
        return original(*args, **kwargs)

    monkeypatch.setattr('spectral_core.validate_measured_spectrum', delayed)
    dialog.compare_button.click()
    dialog.measured.set_value(standard)
    status = dialog.status.text()
    gate.set()
    finish(app, dialog)
    assert dialog.status.text() == status
    assert dialog.validation is None and not legend(dialog)
    assert dialog.compare_button.isEnabled()
    dialog.close()
