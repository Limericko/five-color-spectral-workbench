"""Regression checks for the 13 approved review fixes.

Synthetic spectra separate solver tests from the bundled files' unit mismatch.
The CCT benchmark is the independent published Colour Ohno2013 uv example,
not a value computed from our own implementation.
"""
import csv
import hashlib
import json
import math
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from matplotlib.figure import Figure

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import five_color_reconstruction_tool as m
import runtime_support as runtime
import spectral_colorimetry as color


@pytest.fixture
def synthetic():
    wave = np.arange(380., 781.)
    sources = {
        spec.key: m.Spectrum(wave, np.exp(-((wave - peak) / width) ** 2), spec.key, 'mW/nm')
        for spec, peak, width in zip(m.COLOR_SPECS, [420, 450, 530, 600, 635], [8, 12, 32, 20, 9])
    }
    coefficients = np.array([.1, .2, .3, .4, .5])
    values = np.column_stack([sources[s.key].intensities for s in m.COLOR_SPECS]) @ coefficients
    target = m.Spectrum(wave, values, 'target', 'mW/nm')
    return target, sources, coefficients


def export_rows(path):
    with path.open(encoding='utf-8-sig', newline='') as handle:
        return list(csv.DictReader(handle))


def write_cal(path, peaks, headers=None, waves=(500, 501, 502)):
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(['波长'] + (headers or [str(i) for i in range(1, len(peaks) + 1)]))
        for i, wave in enumerate(waves):
            writer.writerow([wave] + [p * (1 - i * .1) for p in peaks])
    return path


def test_r1_no_target_settings_without_calibration(tmp_path, synthetic):
    target, sources, _ = synthetic
    result = m.solve_reconstruction(target, sources)
    output = m.export_result_bundle(tmp_path, result, None, Figure(), target_levels=[100] * 5)
    rows = export_rows(output / '配比与目标峰值.csv')
    assert all(row['目标档位(0-4095)'] == '' for row in rows)
    assert all(row['标定状态'] == '未标定' for row in rows)


def test_r2_preserves_column_identity_and_sorts_only_by_actual_setting(tmp_path):
    path = write_cal(tmp_path / 'cal.csv', [20, 5, 10])
    curve = m.load_calibration_csv(path, [300, 100, 200])
    assert curve.points == ((100, 5.), (200, 10.), (300, 20.))
    assert curve.column_levels == (300, 100, 200)
    assert curve.mapping_source == '手工逐列指定'
    assert all(p[0] != 0 for p in curve)
    with pytest.raises(ValueError, match='回退'):
        m.load_calibration_csv(path, [100, 200, 300])


def test_r2_requires_mapping_and_accepts_explicit_pwm_header(tmp_path):
    path = write_cal(tmp_path / 'cal.csv', [10, 20])
    with pytest.raises(ValueError, match='没有实际档位'):
        m.load_calibration_csv(path)
    write_cal(path, [20, 10], ['PWM=200', 'PWM=100'])
    curve = m.load_calibration_csv(path)
    assert curve.points == ((100, 10.), (200, 20.))
    with pytest.raises(ValueError, match='不一致'):
        m.load_calibration_csv(path, [100, 200])


@pytest.mark.parametrize('levels', [[100, 100], [-1, 100], [1, 5000], [1.5, 3], [True, 2]])
def test_r2_rejects_bad_levels(levels):
    with pytest.raises(ValueError):
        m.validate_calibration_levels(levels)


def test_r2_reports_extra_columns_and_missing_values(tmp_path):
    path = write_cal(tmp_path / 'cal.csv', [10, 20, 30])
    with pytest.raises(ValueError, match='列数'):
        m.load_calibration_csv(path, [100, 200])
    path.write_text('wave,PWM=100,PWM=200\n500,1,NaN\n501,2,3\n', encoding='utf-8')
    with pytest.raises(ValueError, match='缺测'):
        m.load_calibration_csv(path)


def test_r3_plateau_interior_and_following_interval():
    points = [(0, 0), (100, 5), (200, 5), (300, 10), (400, 10)]
    assert m.calibrate_level(points, 5) == (100, False)
    assert m.calibrate_level(points, 7.5) == (250, False)
    assert m.calibrate_level(points, 10) == (300, False)
    assert m.calibrate_level(points, 11)[1]
    assert m.calibrate_level([(100, 5), (200, 10)], 3)[1]


def test_r4_saturation_and_lower_range_never_export_as_valid_level(tmp_path, synthetic):
    target, sources, _ = synthetic
    result = m.solve_reconstruction(target, sources)
    curves = {
        spec.key: [(0, 0), (4095, result.target_peak_intensities[i] / 2)]
        for i, spec in enumerate(m.COLOR_SPECS)}
    plans = m.channel_plans(result, curves)
    assert all(p.level is None and '超过' in p.calibration_status for p in plans)
    out = m.export_result_bundle(tmp_path, result, None, Figure(), calibration=curves)
    assert all(row['目标档位(0-4095)'] == '' for row in export_rows(out / '配比与目标峰值.csv'))
    curves['red'] = [(100, .9), (200, 1)]
    assert '低于' in m.channel_plans(result, curves)[-1].calibration_status


def test_r4_fullscale_ratio_is_reported_without_assuming_acceptance(synthetic):
    target, sources, _ = synthetic
    result = m.solve_reconstruction(target, sources)
    plans = m.channel_plans(result, {'red': [(0, 0), (4095, 1.)]})
    assert plans[-1].level == round(.5 * 4095)
    assert '基底峰值=1' in plans[-1].note
    assert '待实测' in plans[-1].calibration_status


@pytest.fixture
def app(monkeypatch, tmp_path):
    root = m.tk.Tk()
    root.withdraw()
    dialogs = []
    monkeypatch.setattr(m.messagebox, 'showerror', lambda *a, **k: dialogs.append(a))
    monkeypatch.setattr(m.messagebox, 'showwarning', lambda *a, **k: dialogs.append(a))
    monkeypatch.setattr(m.messagebox, 'showinfo', lambda *a, **k: dialogs.append(a))
    monkeypatch.setattr(runtime, 'application_directory', lambda: tmp_path)
    instance = m.FiveColorReconstructionApp(root)
    instance.allow_unit_mismatch_var.set(True)
    instance._test_dialogs = dialogs
    try:
        yield instance
    finally:
        root.update_idletasks()
        root.destroy()


def test_r5_target_path_and_calibration_mapping_invalidate_all(app):
    app._solve()
    assert app.reconstruction is not None
    app.target_path.set('new_target.csv')
    assert app.reconstruction is None and app.target_spectrum is None
    app.target_path.set(str(ROOT / 'data/Target/MP400A光源950-4-104930.csv'))
    app._solve()
    app.calibration_mapping_vars['red'].set('100,200')
    assert app.reconstruction is None
    assert app.metric_value_vars[('theory', 'RMSE')].get() == '—'


def test_r5_same_path_modified_content_blocks_validation(app, tmp_path):
    original = ROOT / 'data/Target/MP400A光源950-4-104930.csv'
    path = tmp_path / 'target.csv'
    path.write_bytes(original.read_bytes())
    app.target_path.set(str(path))
    app._solve()
    assert app.reconstruction
    path.write_bytes(path.read_bytes() + b'\nchanged content\n')
    app.measured_path.set(str(original))
    app._validate()
    assert app.reconstruction is None and app.validation is None
    assert any('改变' in str(dialog) for dialog in app._test_dialogs)


def test_r5_failed_recalculation_clears_successful_result(app, monkeypatch):
    app._solve()
    assert app.reconstruction
    def fail():
        raise ValueError('read failure')
    monkeypatch.setattr(app, '_load_inputs', fail)
    app._solve()
    assert app.reconstruction is None and app.target_levels == []


def test_r5_invalid_calibration_does_not_reuse_old_curve(app, tmp_path):
    path = write_cal(tmp_path / 'red.csv', [1, 2], ['PWM=100', 'PWM=200'], waves=(630, 631, 632))
    app.calibration_paths['red'] = str(path)
    app._solve()
    assert 'red' in app.calibration
    app.calibration_mapping_vars['red'].set('200,100')
    app._solve()
    assert 'red' not in app.calibration
    assert 'red' in app.calibration_errors
    assert app.target_levels[-1] is None


def test_r5_appearance_of_previously_missing_calibration_is_detected(app, tmp_path):
    path = tmp_path / 'missing.csv'
    app.calibration_paths['red'] = str(path)
    app._solve()
    assert 'red' in app.calibration_errors
    write_cal(path, [1, 2], ['PWM=100', 'PWM=200'], waves=(630, 631, 632))
    assert not app._ensure_current()
    assert app.reconstruction is None


def test_r5_changed_measured_file_blocks_export(app, tmp_path):
    path = tmp_path / 'measured.csv'
    path.write_bytes((ROOT / 'data/Target/MP400A光源950-4-104930.csv').read_bytes())
    app._solve()
    app.measured_path.set(str(path))
    app._validate()
    assert app.validation
    path.write_bytes(path.read_bytes() + b'\nchanged\n')
    assert not app._ensure_current(include_validation=True)
    assert app.validation is None and app._validation_dirty


def test_r5_direct_export_rejects_changed_file(tmp_path, synthetic):
    target, sources, _ = synthetic
    path = tmp_path / 'target.csv'
    np.savetxt(path, np.column_stack((target.wavelengths, target.intensities)), delimiter=',')
    target = m.load_single_spectrum(path)
    result = m.solve_reconstruction(target, sources)
    path.write_text('380,1\n780,2\n', encoding='utf-8')
    with pytest.raises(ValueError, match='改变'):
        m.export_result_bundle(tmp_path, result, None, Figure())


def test_r5_direct_validation_rejects_different_target(synthetic):
    target, sources, _ = synthetic
    result = m.solve_reconstruction(target, sources)
    other = replace(target, intensities=target.intensities * 2)
    with pytest.raises(ValueError, match='不一致'):
        m.validate_measured_spectrum(other, other, result)


def test_r6_partial_band_matches_same_band_colors_and_exports(tmp_path, synthetic):
    target, sources, _ = synthetic
    result = m.solve_reconstruction(target, sources)
    mask = (target.wavelengths >= 500) & (target.wavelengths <= 700)
    measured = replace(target, wavelengths=target.wavelengths[mask], intensities=target.intensities[mask])
    validation = m.validate_measured_spectrum(target, measured, result)
    assert validation.metrics.rmse == 0
    assert m.chromaticity_distance(
        validation.target_chromaticity, validation.measured_chromaticity) == 0
    assert math.isnan(validation.measured_chromaticity.cct)
    output = m.export_result_bundle(tmp_path, result, validation, Figure())
    row = next(row for row in export_rows(output / '色度指标.csv') if row['光谱'] == '实测光谱')
    assert float(row["Δu'v'(相对同波段标准)"]) == 0
    assert float(row['起始波长(nm)']) == 500


def test_r6_no_endpoint_extrapolation(synthetic):
    target, sources, _ = synthetic
    cropped = {}
    for key, source in sources.items():
        mask = (source.wavelengths >= 420) & (source.wavelengths <= 700)
        cropped[key] = replace(source, wavelengths=source.wavelengths[mask],
                               intensities=source.intensities[mask])
    result = m.solve_reconstruction(target, cropped)
    validation = m.validate_measured_spectrum(target, target, result)
    assert validation.wavelengths[0] == 420 and validation.wavelengths[-1] == 700
    assert len(validation.theoretical) == 281


def test_r7_original_peak_independent_of_coarse_target_grid(synthetic):
    target, sources, _ = synthetic
    coarse = replace(target, wavelengths=target.wavelengths[::10], intensities=target.intensities[::10])
    result = m.solve_reconstruction(coarse, sources)
    assert result.maximum_peak_intensities[-1] == 1
    assert result.peak_wavelengths[-1] == 635


def test_r7_peak_outside_evaluation_has_no_target_setting(synthetic):
    target, sources, _ = synthetic
    mask = target.wavelengths <= 625
    target = replace(target, wavelengths=target.wavelengths[mask], intensities=target.intensities[mask])
    result = m.solve_reconstruction(target, sources)
    assert not result.peak_valid[-1]
    assert math.isnan(result.target_peak_intensities[-1])
    assert m.channel_plans(result, {'red': [(0, 0), (4095, 1)]})[-1].level is None


def test_input_duplicates_small_units_and_report():
    with pytest.raises(ValueError, match='独立波长'):
        m._build_spectrum([500, 500], [1, 2], 'duplicate')
    result = m._build_spectrum([500, 501], [1e-12, 2e-12], 'small')
    assert result.intensities[0] == 1e-12
    result = m._build_spectrum([500, 500, 501, 502], [2, 4, -1, math.nan], 'report')
    assert result.intensities.tolist() == [3, 0]
    assert any('重复' in note for note in result.warnings)
    assert any('负强度' in note for note in result.warnings)
    assert any('非有限' in note for note in result.warnings)


def test_input_multicolumn_requires_selection_and_rejects_mode_table(tmp_path):
    path = tmp_path / 'multi.csv'
    path.write_text('波长,标准,实测\n500,1,2\n501,2,4\n', encoding='utf-8')
    with pytest.raises(ValueError, match='显式'):
        m.load_single_spectrum(path)
    assert m.load_single_spectrum(path, intensity_column=2).intensities.tolist() == [2, 4]
    path.write_text('Mode,LED1,LED2\n500,1,2\n501,2,4\n', encoding='utf-8')
    with pytest.raises(ValueError, match='档位'):
        m.load_single_spectrum(path, intensity_column=1)


def test_input_utf16_and_unit_metadata(tmp_path):
    path = tmp_path / 'utf16.csv'
    path.write_text('积分时间(ms),1000\n波长(nm),[mW/nm]\n500,1\n501,2\n', encoding='utf-16')
    spectrum = m.load_single_spectrum(path)
    assert spectrum.unit == 'mW/nm'
    assert dict(spectrum.metadata)['积分时间(ms)'] == '1000'
    assert spectrum.input_file.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_input_gap_not_silently_interpolated(synthetic):
    target, sources, _ = synthetic
    keep = (target.wavelengths < 550) | (target.wavelengths > 600)
    measured = replace(target, wavelengths=target.wavelengths[keep], intensities=target.intensities[keep])
    with pytest.raises(ValueError, match='缺口'):
        m.validate_measured_spectrum(target, measured)


def test_zero_measured_light_is_valid_but_has_no_chromaticity(synthetic):
    target, _, _ = synthetic
    dark = replace(target, intensities=np.zeros_like(target.intensities))
    validation = m.validate_measured_spectrum(target, dark)
    assert validation.metrics.rmse > 0
    assert math.isnan(validation.measured_chromaticity.x)


def test_bundled_unit_mismatch_blocks_hardware_settings():
    sources = m.load_combined_sources(ROOT / 'data/base_source/5LED02.csv')
    target = m.load_single_spectrum(ROOT / 'data/Target/MP400A光源950-4-104930.csv')
    assert target.unit == 'mW/nm' and sources['red'].unit == 'mW/m2/nm'
    with pytest.raises(ValueError, match='单位不一致'):
        m.solve_reconstruction(target, sources)
    result = m.solve_reconstruction(target, sources, allow_unit_mismatch=True)
    assert not result.units_compatible
    assert all(plan.level is None for plan in m.channel_plans(
        result, {spec.key: [(0, 0), (4095, 100)] for spec in m.COLOR_SPECS}))


def test_weighted_metrics_agree_with_manual_trapezoid():
    wave = np.array([380., 381., 390.])
    reference = np.array([1., 2., 1.])
    candidate = np.array([0., 1., 0.])
    metrics = m.calculate_metrics(reference, candidate, wave)
    assert metrics.rmse == pytest.approx(1)
    assert metrics.mae == pytest.approx(1)
    assert metrics.reference_integral == pytest.approx(15)
    assert metrics.candidate_integral == pytest.approx(5)
    assert metrics.relative_rmse_percent == pytest.approx(100 / 1.5)


def test_nonuniform_solver_recovers_known_coefficients_and_scale(synthetic):
    target, sources, expected = synthetic
    indices = np.unique(np.r_[np.arange(0, 151), np.arange(150, 401, 5)])
    target = replace(target, wavelengths=target.wavelengths[indices], intensities=target.intensities[indices])
    result = m.solve_reconstruction(target, sources)
    assert result.coefficients == pytest.approx(expected, abs=1e-10)
    assert result.matrix_rank == 5
    assert result.metrics.weighting == '波长梯形积分权重'
    assert abs(sum(b.integral_difference for b in result.metrics.bands)) < 1e-10
    tiny_sources = {key: replace(s, intensities=s.intensities * 1e-12) for key, s in sources.items()}
    tiny = m.solve_reconstruction(replace(target, intensities=target.intensities * 1e-12), tiny_sources)
    assert tiny.coefficients == pytest.approx(expected, abs=1e-9)


def test_rank_deficiency_is_reported(synthetic):
    target, sources, _ = synthetic
    sources['red'] = replace(sources['orange'], name='red')
    result = m.solve_reconstruction(target, sources)
    assert result.matrix_rank < 5
    assert any('不唯一' in note for note in result.warnings)


def test_cie_official_checksum_and_independent_target_xy():
    cmf = color.load_cmf()
    assert cmf.shape == (471, 4)
    target = m.load_single_spectrum(ROOT / 'data/Target/MP400A光源950-4-104930.csv')
    coordinates = color.compute_chromaticity(target.wavelengths, target.intensities)
    # Independently calculated during the review using the official CSV.
    assert coordinates.x == pytest.approx(.35503946658539376, abs=1e-12)
    assert coordinates.y == pytest.approx(.3749631250832681, abs=1e-12)
    assert coordinates.up == pytest.approx(.20917038799870655, abs=1e-12)
    assert coordinates.vp == pytest.approx(.49704378503234276, abs=1e-12)


def test_cie_corrupt_data_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / 'bad.csv'
    path.write_text('360,0,0,0\n', encoding='utf-8')
    color.load_cmf.cache_clear()
    try:
        monkeypatch.setattr(color, 'resource_path', lambda relative: path)
        with pytest.raises(ValueError, match='校验失败'):
            color.load_cmf()
    finally:
        color.load_cmf.cache_clear()


def test_cie_reference_accepts_lf_and_crlf_checkouts(tmp_path, monkeypatch):
    # The same CIE lines are checked out with LF on Linux and CRLF on Windows;
    # both byte forms are pinned, anything else stays rejected.
    raw_lf = (ROOT / 'data/reference/CIE_xyz_1931_2deg.csv').read_bytes().replace(b'\r\n', b'\n')
    raw_crlf = raw_lf.replace(b'\n', b'\r\n')
    for name, payload, expected in (
            ('lf.csv', raw_lf, color.CMF_MD5_LF),
            ('crlf.csv', raw_crlf, color.CMF_MD5)):
        assert hashlib.md5(payload).hexdigest() == expected
        path = tmp_path / name
        path.write_bytes(payload)
        color.load_cmf.cache_clear()
        try:
            monkeypatch.setattr(color, 'resource_path', lambda relative: path)
            assert color.load_cmf().shape == (471, 4)
        finally:
            color.load_cmf.cache_clear()


def test_no_color_extrapolation_beyond_reference():
    with pytest.raises(ValueError, match='禁止外推'):
        color.compute_chromaticity(np.array([350., 850.]), np.ones(2))


def test_cct_duv_independent_published_ohno_reference():
    temperature, duv, status = color.cct_duv(.1978, .3122 * 1.5)
    assert temperature == pytest.approx(6507.4738, abs=.2)
    assert duv == pytest.approx(.00322335, abs=5e-7)
    assert '1960' in status


def test_cct_on_planck_locus_and_sign():
    for temperature in (2000, 3000, 6500, 12000, 30000):
        u, v = color.planckian_uv(temperature)
        recovered, duv, _ = color.cct_duv(u, v * 1.5)
        assert recovered == pytest.approx(temperature, rel=2e-6)
        assert abs(duv) < 1e-8
    u, v = color.planckian_uv(6500)
    assert color.cct_duv(u, (v + .005) * 1.5)[1] > 0
    assert color.cct_duv(u, (v - .005) * 1.5)[1] < 0


def test_saturated_led_does_not_receive_misleading_cct(synthetic):
    _, sources, _ = synthetic
    red = sources['red']
    coordinates = color.compute_chromaticity(red.wavelengths, red.intensities)
    assert math.isnan(coordinates.cct)
    assert coordinates.cct_status


def test_export_contains_reproducibility_and_metric_semantics(tmp_path, synthetic):
    target, sources, _ = synthetic
    result = m.solve_reconstruction(target, sources)
    validation = m.validate_measured_spectrum(target, target, result)
    out = m.export_result_bundle(tmp_path, result, validation, Figure())
    manifest = json.loads((out / '计算记录.json').read_text(encoding='utf-8'))
    assert manifest['program']['app_version'] == runtime.APP_VERSION
    assert manifest['matrix']['rank'] == 5
    assert manifest['cie']['md5'] == color.CMF_MD5
    assert '未设置' in manifest['acceptance']
    assert (out / '分波段误差.csv').is_file()
    assert 'sum(w*残差' in (out / '指标说明.txt').read_text(encoding='utf-8')
    assert all(row['验收状态'] == '未设置合格阈值' for row in export_rows(out / '评价指标.csv'))
    assert (out / '导出状态.txt').read_text(encoding='utf-8').startswith('导出完成')


def test_export_failure_leaves_explicit_incomplete_marker(tmp_path, synthetic):
    target, sources, _ = synthetic
    result = m.solve_reconstruction(target, sources)
    class BrokenFigure:
        def savefig(self, *args, **kwargs):
            raise OSError('disk failure')
    with pytest.raises(OSError, match='disk failure'):
        m.export_result_bundle(tmp_path, result, None, BrokenFigure())
    folder = next(tmp_path.iterdir())
    assert (folder / '导出状态.txt').read_text(encoding='utf-8').startswith('导出未完成')


def test_export_rejects_validation_from_another_reconstruction(tmp_path, synthetic):
    target, sources, _ = synthetic
    result = m.solve_reconstruction(target, sources)
    validation = m.validate_measured_spectrum(target, target, result)
    other_sources = {key: replace(s, intensities=s.intensities * 2) for key, s in sources.items()}
    other_result = m.solve_reconstruction(target, other_sources)
    with pytest.raises(ValueError, match='不匹配'):
        m.export_result_bundle(tmp_path, other_result, validation, Figure())


def test_exception_log_and_callback_are_written(tmp_path, monkeypatch, app):
    monkeypatch.setattr(runtime, 'application_directory', lambda: tmp_path)
    try:
        raise ValueError('audit log marker')
    except ValueError:
        path = runtime.log_exception('test')
        app._report_callback_exception(*sys.exc_info())
    assert path == tmp_path / 'startup_error.log'
    assert 'audit log marker' in path.read_text(encoding='utf-8')
    assert app._test_dialogs


def test_log_falls_back_when_application_location_is_not_a_directory(tmp_path, monkeypatch):
    occupied = tmp_path / 'occupied'
    occupied.write_text('file', encoding='utf-8')
    monkeypatch.setattr(runtime, 'application_directory', lambda: occupied)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    try:
        raise OSError('fallback marker')
    except OSError:
        path = runtime.log_exception('fallback check')
    assert path == tmp_path / 'local/FiveColorTool/logs/startup_error.log'
    assert 'fallback marker' in path.read_text(encoding='utf-8')
