"""Known-answer local feedback models, guarded failure modes and provenance."""
from dataclasses import replace
import csv
import json

import numpy as np
import pytest
from matplotlib.figure import Figure

import feedback_prediction as fp
import five_color_reconstruction_tool as m


@pytest.fixture
def prediction_case():
    wave = np.unique(np.r_[np.arange(380., 781., 2), [421., 451., 529., 603., 635.]])
    matrix = np.column_stack([np.exp(-.5 * ((wave - p) / 13) ** 2)
                              for p in (421, 451, 529, 603, 635)])
    gains = np.array([.9, 1.2, .8, 1.1, 1.])
    actual = np.array([2000] * 5)
    wanted = np.array([1800, 2200, 1900, 2100, 2000])
    def make(actual=actual, wanted=wanted, response=None, background=0., missing=False):
        response = response or (lambda value: np.asarray(value) / 4095)
        sources = {spec.key: m.Spectrum(wave, matrix[:, i], spec.key, 'mW/nm')
                   for i, spec in enumerate(m.COLOR_SPECS)}
        target = m.Spectrum(wave, matrix @ (gains * response(wanted)), 'target', 'mW/nm')
        measured = m.Spectrum(wave, matrix @ (gains * response(actual)) + background, 'measured', 'mW/nm')
        result = m.solve_reconstruction(target, sources)
        levels = {s.key: int(actual[i]) for i, s in enumerate(m.COLOR_SPECS)}
        if missing:
            levels.pop('red')
        validation = m.validate_measured_spectrum(target, measured, result, actual_levels=levels)
        return result, validation
    return make, wanted


def test_single_measurement_recovers_known_pwm_with_explicit_linear_model(prediction_case):
    make, wanted = prediction_case
    r, v = make()
    p = m.predict_next_levels(r, v, allow_linear=True)
    assert [c.suggested for c in p.channels] == list(wanted)
    assert p.predicted_metrics.rmse < 1e-12
    assert p.decomposition_error < 1e-12
    assert v.actual_levels == (2000,) * 5
    assert not p.predicted.flags.writeable
    assert p.before_metrics.rmse > 0


def test_no_silent_assumed_linear_curve(prediction_case):
    make, _ = prediction_case
    r, v = make()
    with pytest.raises(ValueError, match='线性近似'):
        m.predict_next_levels(r, v)


def curves(tmp_path, levels=(0, 1000, 2000, 3000, 4095), values=None):
    values = np.asarray(levels) ** 2 / 4095 ** 2 if values is None else values
    path = tmp_path / 'calibration.csv'
    path.write_text('explicit calibration fixture', encoding='utf-8')
    return {s.key: m.CalibrationCurve(tuple(zip(levels, values)), m.file_snapshot(path),
                                     levels, '文件 PWM 表头', 'mW/nm')
            for s in m.COLOR_SPECS}


def test_nonlinear_calibration_ratios_recover_known_pwm(prediction_case, tmp_path):
    make, wanted = prediction_case
    cal = curves(tmp_path)
    points = cal['red'].points
    response = lambda value: np.interp(value, [p[0] for p in points], [p[1] for p in points])
    r, v = make(response=response)
    p = m.predict_next_levels(r, v, cal)
    assert [c.suggested for c in p.channels] == list(wanted)
    assert p.predicted_metrics.rmse < 1e-12
    assert all(c.method == '标定曲线＋本次混光' for c in p.channels)


def test_already_matching_spectrum_keeps_actual_even_on_plateau(prediction_case, tmp_path):
    make, _ = prediction_case
    cal = curves(tmp_path, values=[0, .2, .2, .8, 1.])
    response = lambda value: np.interp(value, [0, 1000, 2000, 3000, 4095], [0, .2, .2, .8, 1.])
    r, v = make(wanted=np.array([2000] * 5), response=response)
    p = m.predict_next_levels(r, v, cal)
    assert all(c.suggested == c.current for c in p.channels)
    assert np.array_equal(p.predicted, v.measured)


def test_step_limits_and_integer_predictions_never_worsen_model_error(prediction_case):
    make, _ = prediction_case
    r, v = make(wanted=np.array([700, 3600, 800, 3500, 700]))
    p = m.predict_next_levels(r, v, allow_linear=True, step_fraction=.10)
    assert all(1800 <= c.suggested <= 2200 for c in p.channels)
    assert p.predicted_metrics.rmse < p.before_metrics.rmse
    assert any('边界' in c.note for c in p.channels)
    assert np.all(p.predicted >= 0)


def test_hardware_ceiling_cannot_be_exceeded_even_when_target_unreachable(prediction_case):
    make, _ = prediction_case
    r, v = make(actual=np.array([4000] * 5), wanted=np.array([5000] * 5))
    p = m.predict_next_levels(r, v, allow_linear=True)
    assert all(c.suggested == 4095 for c in p.channels)
    assert p.predicted_metrics.rmse > 0
    assert p.predicted_metrics.rmse < p.before_metrics.rmse


def test_dark_target_has_finite_spectrum_and_explicit_undefined_relative_metrics(prediction_case, tmp_path):
    make, _ = prediction_case
    r, v = make(wanted=np.zeros(5, dtype=int))
    p = m.predict_next_levels(r, v, allow_linear=True)
    assert all(c.suggested == 1600 for c in p.channels)
    assert np.all(np.isfinite(p.predicted)) and np.all(p.predicted >= 0)
    m.export_prediction_files(tmp_path, p)
    payload = json.loads((tmp_path / '下一轮预测记录.json').read_text(encoding='utf-8'))
    assert payload['predicted_metrics']['relative_rmse_percent'] is None


def test_zero_channel_is_frozen_not_invented_from_one_mixture(prediction_case):
    make, _ = prediction_case
    r, v = make(actual=np.array([0, 2000, 2000, 2000, 2000]))
    p = m.predict_next_levels(r, v, allow_linear=True)
    assert p.channels[0].suggested == 0
    assert p.channels[0].method == '保持关闭'


def test_weak_contribution_stays_at_recorded_pwm(prediction_case):
    make, _ = prediction_case
    r, v = make(response=lambda value: np.asarray(value) / 4095 * np.array([1e-8, 1, 1, 1, 1]))
    p = m.predict_next_levels(r, v, allow_linear=True)
    assert p.channels[0].suggested == 2000
    assert '贡献过弱' in p.channels[0].note


@pytest.mark.parametrize('reason', ['missing', 'zero', 'unit', 'unknown', 'decomposition', 'rank', 'signature'])
def test_unidentifiable_or_inconsistent_measurements_are_blocked(prediction_case, reason):
    make, _ = prediction_case
    if reason == 'missing':
        r, v = make(missing=True)
    elif reason == 'zero':
        r, v = make(actual=np.zeros(5, dtype=int))
    elif reason == 'decomposition':
        r, v = make(background=.5)
    else:
        r, v = make()
    if reason == 'unit':
        r = replace(r, units_compatible=False)
    elif reason == 'unknown':
        v = replace(v, input_details=({'unit': ''},))
    elif reason == 'rank':
        matrix = r.source_matrix.copy()
        matrix[:, 1] = matrix[:, 0]
        r = replace(r, source_matrix=matrix)
    elif reason == 'signature':
        v = replace(v, reconstruction_signature='different')
    with pytest.raises(ValueError):
        m.predict_next_levels(r, v, allow_linear=True)


def test_invalid_calibration_is_frozen_even_if_linear_enabled(prediction_case, tmp_path):
    make, _ = prediction_case
    r, v = make()
    cal = curves(tmp_path)
    p = m.predict_next_levels(r, v, cal, errors={'red': '档位对应错误'}, allow_linear=True)
    assert p.channels[-1].suggested == p.channels[-1].current
    assert '档位对应错误' in p.channels[-1].note


def test_no_calibration_extrapolation_or_implied_unit_conversion(prediction_case, tmp_path):
    make, _ = prediction_case
    r, v = make()
    cal = curves(tmp_path, levels=(1800, 2000, 2050))
    p = m.predict_next_levels(r, v, cal)
    assert all(1800 <= c.suggested <= 2050 for c in p.channels)
    cal['red'] = replace(cal['red'], unit='mW/m2/nm')
    p = m.predict_next_levels(r, v, cal, allow_linear=True)
    assert p.channels[-1].suggested == p.channels[-1].current
    assert '单位' in p.channels[-1].note


def test_partial_band_requires_all_active_peaks(prediction_case):
    make, _ = prediction_case
    r, v = make()
    mask = (v.wavelengths >= 400) & (v.wavelengths <= 680)
    cropped = replace(v, wavelengths=v.wavelengths[mask], target=v.target[mask], measured=v.measured[mask])
    p = m.predict_next_levels(r, cropped, allow_linear=True)
    assert p.wavelengths[0] == 400 and p.wavelengths[-1] == 680
    assert any('公共波段' in note for note in p.warnings)
    mask = (v.wavelengths >= 500) & (v.wavelengths <= 680)
    cropped = replace(v, wavelengths=v.wavelengths[mask], target=v.target[mask], measured=v.measured[mask])
    with pytest.raises(ValueError, match='主峰'):
        m.predict_next_levels(r, cropped, allow_linear=True)


def test_prediction_export_binds_measurement_and_does_not_replace_actual(prediction_case, tmp_path):
    make, wanted = prediction_case
    r, v = make()
    p = m.predict_next_levels(r, v, allow_linear=True)
    output = m.export_result_bundle(tmp_path, r, v, Figure(), prediction=p)
    with (output / '下一轮建议档位.csv').open(encoding='utf-8-sig') as handle:
        rows = list(csv.DictReader(handle))
    assert [row['LED通道'] for row in rows] == ['LED1', 'LED2', 'LED3', 'LED4', 'LED5']
    assert rows[0]['下一轮建议档位(未实测)'] == str(wanted[-1])
    actual = (output / '实测配准档位.csv').read_text(encoding='utf-8-sig')
    assert actual.count(',2000,') == 5
    record = json.loads((output / '下一轮预测记录.json').read_text(encoding='utf-8'))
    assert record['status'] == '模型建议，未经硬件复测'
    changed = replace(v, actual_levels=(2100,) * 5)
    with pytest.raises(ValueError, match='预测与当前'):
        m.export_result_bundle(tmp_path, r, changed, Figure(), prediction=p)
    assert len(list(tmp_path.glob('五色光源重建结果_*'))) == 1


def test_changed_calibration_file_invalidates_prediction(prediction_case, tmp_path):
    make, _ = prediction_case
    r, v = make()
    cal = curves(tmp_path)
    p = m.predict_next_levels(r, v, cal)
    (tmp_path / 'calibration.csv').write_text('changed', encoding='utf-8')
    with pytest.raises(ValueError):
        fp.ensure_prediction_current(p, r, v, cal, {})


@pytest.mark.parametrize('step', [0, .001, .8, float('nan')])
def test_invalid_adjustment_scope(prediction_case, step):
    make, _ = prediction_case
    r, v = make()
    with pytest.raises(ValueError, match='调整范围'):
        m.predict_next_levels(r, v, allow_linear=True, step_fraction=step)
