"""Production acquisition boundaries and preparation controls."""
from pathlib import Path

import pytest

import group_optimization as opt
import group_transfer as gt
import production_service as service
from test_production_store import ANCHOR, base, curves, write_spectrum


def test_vendor_model_binary_suffix_leaves_spectrum_bytes_strict():
    import spectral_core as api
    raw = '类型,OHSP350MU'.encode('gb18030') + b'\x01\xdc\x05OHS\r\n'
    data = '波长(nm),强度\r\n390,0.0042\r\n'.encode('gb18030')
    assert api._decode_text(raw + data).splitlines() == ['类型,OHSP350MU', '波长(nm),强度', '390,0.0042']
    with pytest.raises(ValueError, match='编码'):
        api._decode_text(raw + data + b'391,\xff\r\n')


def test_only_workbench_ohsp_exports_inherit_legacy_raw_unit():
    import spectral_core as api
    rows = [['来源', 'OHSP 实测'], ['采集类型', '单路标定', '单路标定'], ['波长(nm)', 'PWM=100', 'PWM=200']]
    assert api._spectrum_metadata(rows, 2)[0] == 'counts/a.u.'
    assert api._spectrum_metadata(rows[1:], 2)[0] == ''
    assert api._spectrum_metadata([*rows, ['强度单位', 'mW/nm', 'mW/nm']], 2)[0] == 'mW/nm'


def csv_file(tmp_path, base, header, *, columns=1, name='scan.csv'):
    path = tmp_path / name
    spectrum = base.anchor_measured
    rows = (','.join([str(wave)] + [str(value)] * columns)
            for wave, value in zip(spectrum.wavelengths, spectrum.intensities))
    path.write_text(header + '\n' + '\n'.join(rows), encoding='utf-8-sig')
    return str(path)


def preparation(base, standard, anchor):
    return dict(standard=standard, anchor=anchor,
                calibration={key: (curve.input_file.path, '') for key, curve in base.curves},
                actual=ANCHOR, confirmed=True,
                settings=dict(method=opt.LEGACY, mode=gt.MATLAB_MODE, alignment_sample=57))


@pytest.mark.parametrize('header,column', [
    ('记录类型,单路叠加预测，非标准，未实测\n波长(nm),mW/nm', 1),
    ('数据来源,模拟数据\n波长(nm),第一列,第二列', 2),
    ('Wavelength (nm),Measured,Predicted intensity', 2),
    ('波长(nm),本次实测,下一轮模型预测(未实测)', 2),
    ('波长(nm),标准光谱,理论重建光谱', 2),
    ('Record Type,Simulated\nWavelength,Intensity', 1),
    ('simulated,true\nWavelength,First,Second', 2),
    ('记录类型,局部反馈预测，来源为 bench.csv\n波长(nm),mW/nm', 1),
])
@pytest.mark.parametrize('role', ['measurement', 'anchor'])
def test_explicit_nonmeasurement_rejected_for_both_roles(tmp_path, base, header, column, role):
    path = csv_file(tmp_path, base, header, columns=column)
    selection = (path, str(column))
    with pytest.raises(ValueError, match='实测'):
        if role == 'measurement':
            service.compare_measurement(base, 3, dict(path=path, column=column, actual=ANCHOR))
        else:
            service.prepare_batch(preparation(base, selection, selection))


def test_mixed_export_preserves_reference_and_operator_pwm(tmp_path, base):
    path = csv_file(tmp_path, base, '波长(nm),本次实测,下一轮模型预测(未实测)',
                    columns=2, name='predicted_模拟.csv')
    values = preparation(base, (path, '2'), (path, '1'))
    batch = service.prepare_batch(values)
    assert batch.anchor_levels == ANCHOR
    assert dict(batch.standard.metadata)['选择的强度列'] == '2'
    actual = (0, 31, 22, 13, 4)
    record = service.compare_measurement(batch, 3, dict(path=path, column='1', actual=actual))
    assert record.actual_levels == actual
    with pytest.raises(ValueError):
        service.compare_measurement(batch, 3, dict(path=path, column='1', actual=('',) * 5))
    comparison, = service.compare_batches((path, '2'), [('mixed', (path, '2'))], gt.MATLAB_MODE, 57)
    assert comparison.overlap == pytest.approx(100)


def test_measured_labels_and_filename_metadata_are_not_simulation_declarations(tmp_path, base):
    path = csv_file(tmp_path, base, 'Source,predicted.csv\nSimulated,false\n记录类型,真实采集（非模拟）\n'
                    'Wavelength,Measured (not simulated)')
    record = service.compare_measurement(base, 1, dict(path=path, actual=ANCHOR))
    assert record.actual_levels == ANCHOR


@pytest.mark.parametrize('header,reason', [('G实际档位,0', 'G 档位不符'), ('采集类型,五色基底', '单路测量')])
def test_wrong_capture_cannot_be_saved_or_used_as_anchor(tmp_path, base, header, reason):
    path = csv_file(tmp_path, base, header + '\n波长(nm),mW/nm')
    with pytest.raises(ValueError, match=reason):
        service.compare_measurement(base, 3, dict(path=path, actual=ANCHOR))
    with pytest.raises(ValueError, match=reason):
        service.prepare_batch(preparation(base, (path, ''), (path, '')))


def test_explicit_simulated_calibration_rejected(tmp_path, base):
    anchor = (write_spectrum(tmp_path / 'anchor.csv', base.anchor_measured), '')
    values = preparation(base, anchor, anchor)
    key, curve = base.curves[0]
    path = tmp_path / 'calibration.csv'
    path.write_text('记录类型,模拟标定\n' + Path(curve.input_file.path).read_text(encoding='utf-8'),
                    encoding='utf-8')
    values['calibration'][key] = (str(path), '')
    with pytest.raises(ValueError, match='实测'):
        service.prepare_batch(values)


def test_preparation_controls_follow_effective_method_and_template():
    from PySide6.QtWidgets import QApplication, QGroupBox
    from qt_preparation import PreparationForm
    app = QApplication.instance() or QApplication([])
    form = PreparationForm()
    advanced = next(box for box in form.findChildren(QGroupBox) if box.isCheckable())
    advanced.setChecked(True)
    raw = '原始强度'
    for method in (opt.FIXED_A, opt.OPTIMIZED):
        form.load(dict(settings=dict(method=method, mode=raw)))
        assert form.values()['settings']['method'] == method
        assert not advanced.isAncestorOf(form.method)
        if method == opt.OPTIMIZED:
            assert form.method.currentText() == '可调橙光 · 五路联调'
        assert form.values()['settings']['mode'] == gt.MATLAB_MODE
        assert not form.mode.isEnabled() and form.point.isEnabled()
        assert form.threshold.isEnabled() and form.allow_low.isEnabled()
        assert form.targets.isEnabled() == (method == opt.OPTIMIZED)
    form.method.setCurrentText(opt.LEGACY)
    form.mode.setCurrentText(raw)
    assert form.mode.isEnabled() and not form.point.isEnabled()
    assert not any(w.isEnabled() for w in (form.targets, form.threshold, form.allow_low))
    form.mode.setCurrentText(gt.MATLAB_MODE)
    assert form.point.isEnabled()
    form.mode.setCurrentText(raw)
    form.method.setCurrentText(opt.FIXED_A)
    assert form.mode.currentText() == gt.MATLAB_MODE and not form.mode.isEnabled()
    for method, expected in ((opt.LEGACY, raw), (opt.OPTIMIZED, gt.MATLAB_MODE)):
        form.load(template=dict(settings=dict(mode=raw, method=method)))
        assert form.mode.currentText() == expected
        assert not any(w.isEnabled() for w in (form.mode, form.method, form.point,
                                               form.targets, form.threshold, form.allow_low))
    assert form.levels.values() == ('',) * 5
    form.close()
    app.processEvents()
