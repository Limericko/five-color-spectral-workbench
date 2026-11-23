"""MATLAB point alignment equivalence, bounded five-channel transfer and UI evidence."""
import csv
import json
from dataclasses import replace

import numpy as np
import pytest

from test_group_transfer import setup_curves, setup_ui, ANCHOR
from test_workbench_ui import workbench
import five_color_reconstruction_tool as m
import group_transfer as gt


def test_matlab_same_grid_exact_formula_not_peak_normalization():
    wave = np.arange(350., 1001.)
    a = 2+np.sin(wave/50)**2
    b = 1+np.cos(wave/60)**2
    reference = m.Spectrum(wave, a, unit='W/nm')
    candidate = m.Spectrum(wave, b, unit='mW/m2/nm')
    result = gt.compare_spectra(m, reference, candidate, gt.MATLAB_MODE, 'standard')
    gain = a[298]/b[298]
    np.testing.assert_array_equal(result.reference, a)
    np.testing.assert_array_equal(result.candidate, gain*b)
    np.testing.assert_array_equal(candidate.intensities, b)
    assert result.gain == gain and result.alignment_wavelength == 648
    assert result.alignment_sample == 299
    assert result.candidate[298] == pytest.approx(a[298])
    assert max(result.candidate) != pytest.approx(max(a))
    assert result.overlap < 100


def test_alignment_uses_reference_original_index_and_physical_wavelength():
    wave = np.arange(350., 1001.)
    reference = m.Spectrum(wave, wave+10)
    cw = np.arange(381., 780., 2)
    candidate = m.Spectrum(cw, (cw+10)/3)
    result = gt.compare_spectra(m, reference, candidate, gt.MATLAB_MODE, 'standard')
    assert result.alignment_wavelength == 648
    assert result.gain == pytest.approx(3)
    assert result.overlap == pytest.approx(100)
    assert result.wavelengths[0] == 381


def test_file_loading_preserves_matlab_original_sample_number_and_old_reader(tmp_path):
    wave = np.arange(300., 951.)
    reference_values = 1+np.sin(wave/47)**2
    candidate_values = 2+np.cos(wave/59)**2
    paths = [tmp_path/'reference.csv', tmp_path/'candidate.csv']
    for path, intensity in zip(paths, (reference_values, candidate_values)):
        np.savetxt(path, np.column_stack((wave, intensity)), delimiter=',',
                   header='波长(nm),mW/nm', comments='', encoding='utf-8')
    ref, candidate = [m.load_single_spectrum(p, visible_only=False) for p in paths]
    result = gt.compare_spectra(m, ref, candidate, gt.MATLAB_MODE, 'standard')
    assert len(ref.wavelengths) == 651 and result.alignment_wavelength == 598
    np.testing.assert_array_equal(result.candidate,
        candidate_values*(reference_values[298]/candidate_values[298]))
    old = m.load_single_spectrum(paths[0])
    assert len(old.wavelengths) == 401 and old.wavelengths[298] == 678


@pytest.mark.parametrize('bad', ['380,1\\n381,nan\\n382,2', '380,1\\n380,2\\n382,3',
                                  '380,1\\n382,2\\n381,3', '380,1\\n381,-1\\n382,3'])
def test_original_index_mode_rejects_data_cleanup_that_would_shift_points(tmp_path, bad):
    path = tmp_path/'bad.csv'
    path.write_text('波长(nm),mW/nm\n'+bad.replace('\\n', '\n'), encoding='utf-8')
    with pytest.raises(ValueError, match='原始点号'):
        m.load_single_spectrum(path, visible_only=False)


@pytest.mark.parametrize('point', [0, -1, '1.5', '', True, 700])
def test_invalid_alignment_point_is_not_silently_replaced(point):
    spectrum = m.Spectrum(np.arange(380., 781.), np.ones(401))
    with pytest.raises(ValueError, match='对齐|点'):
        gt.compare_spectra(m, spectrum, spectrum, gt.MATLAB_MODE, 'standard', alignment_sample=point)


def test_alignment_zero_weak_and_outside_common_band_rejected():
    spectrum = m.Spectrum(np.arange(350., 1001.), np.ones(651))
    for value in (0., 1e-14):
        altered = spectrum.intensities.copy()
        altered[298] = value
        with pytest.raises(ValueError, match='接近零'):
            gt.compare_spectra(m, spectrum, replace(spectrum, intensities=altered),
                               gt.MATLAB_MODE, 'standard')
    narrow = m.Spectrum(np.arange(680., 781.), np.ones(101))
    with pytest.raises(ValueError, match='公共波段'):
        gt.compare_spectra(m, spectrum, narrow, gt.MATLAB_MODE, 'standard')


def test_all_five_channels_share_scale_no_clipping_and_anchor_is_exact(tmp_path):
    curves = setup_curves(tmp_path, nonlinear=True)
    anchor = (2000, 730, 1250, 390, 83)
    measured = gt.model_spectrum(m, curves, anchor)
    batch = gt.predict_groups(m, curves, measured, measured, anchor,
                              mode=gt.MATLAB_MODE, confirmed=True)
    assert all(g.complete and g.predicted is not None for g in batch.groups)
    assert tuple(c.suggested for c in batch.groups[2].channels) == anchor
    assert batch.groups[-1].output_scale < 1
    for group in batch.groups:
        if group.number == 3:
            continue
        for channel in group.channels:
            pwm, peaks = np.array(curves[channel.key].points).T
            expected = np.interp(channel.anchor, pwm, peaks)*channel.ratio*group.output_scale
            assert channel.desired_peak == pytest.approx(expected)
            assert 0 <= channel.suggested <= min(4095, max(pwm))
    for group in batch.groups:
        assert group.shape_comparison is not None
        assert group.shape_comparison.alignment_sample == 299


def test_low_level_uses_explicit_off_to_first_measurement_estimate(tmp_path):
    curves = setup_curves(tmp_path)
    minimum = tuple(min(c.column_levels) for c in curves.values())
    # Dict order is the same A/R/G/B/UV order used by the fixture.
    channels, _ = gt._shape_channels(curves, minimum, 0)
    assert all('低于最低' in c.note for c in channels)
    levels = tuple(c.suggested for c in channels)
    estimated = gt.model_spectrum(m, curves, levels, allow_low_estimate=True)
    expected = np.zeros_like(estimated.intensities)
    for curve, level in zip(curves.values(), levels):
        first_pwm, first = min(zip(curve.column_levels, curve.spectra))
        expected += np.interp(estimated.wavelengths, first.wavelengths, first.intensities)*level/first_pwm
    np.testing.assert_allclose(estimated.intensities, expected)
    with pytest.raises(ValueError, match='超出'):
        gt.model_spectrum(m, curves, levels)


def test_reversal_is_retained_segment_inverse_and_plateau_tie_are_explicit(tmp_path):
    curves = setup_curves(tmp_path)
    original = curves['blue']
    points = ((18, .4), (99, .3), (151, .6), (480, 1.))
    curves['blue'] = replace(original, points=points, response_error='18→99回退')
    actual = (650, 320, 510, 123, 33)
    channels, _ = gt._shape_channels(curves, actual, 1)
    blue = channels[3]
    assert blue.suggested is not None
    assert '逐段' in blue.note and '回退' in blue.note
    assert curves['blue'].points == points
    flat = tuple((p, .5) for p, _ in original.points)
    curves['blue'] = replace(original, points=flat)
    channels, _ = gt._shape_channels(curves, actual, 2)
    assert '多解' in channels[3].note
    assert channels[3].suggested == 123


def test_shape_records_use_shared_standard_and_export_parameters_and_arrays(tmp_path):
    curves = setup_curves(tmp_path)
    measured = gt.model_spectrum(m, curves, ANCHOR)
    batch = gt.predict_groups(m, curves, measured, measured, ANCHOR,
                              mode=gt.MATLAB_MODE, confirmed=True, alignment_sample=250)
    group = batch.groups[0]
    levels = tuple(c.suggested for c in group.channels)
    record = gt.record_measurement(m, batch, 1, replace(measured, intensities=measured.intensities*7), levels)
    assert record.comparison.overlap == pytest.approx(100)
    assert record.comparison.gain == pytest.approx(1/7)
    assert record.comparison.alignment_sample == 250
    assert '共用参考' in record.comparison.reference_name
    folder = gt.export_transfer_session(tmp_path/'out', [batch], [record], active_id=batch.identity)/'批次01'
    doc = json.loads((folder.parent/'完整记录.json').read_text(encoding='utf-8'))
    comp = doc['batches'][0]['measurements'][0]['comparison']
    assert comp['alignment_sample'] == 250 and comp['gain'] == pytest.approx(1/7)
    arrays = (folder/'十一组建议数组.m').read_text(encoding='utf-8')
    for index, name in enumerate(('aa', 'bb_r', 'bb_g', 'bb_b', 'bb_uv')):
        assert f'{name} = [{", ".join(str(g.channels[index].suggested) for g in batch.groups)}];' in arrays
    with (folder/'十一组建议汇总.csv').open(encoding='utf-8-sig') as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 11 and rows[0]['对齐点号'] == '250'


def test_ui_default_single_point_plot_and_edit_invalidate(workbench, tmp_path):
    app = workbench
    setup_ui(app, tmp_path)
    assert app.transfer_mode.get() == gt.MATLAB_MODE
    batch = app.transfer_batch
    assert batch.anchor_comparison.alignment_sample == 299
    app.transfer_tree.selection_set('1')
    app._select_transfer_group()
    comp = batch.groups[0].shape_comparison
    np.testing.assert_array_equal(app.transfer_lines[0].get_ydata(), comp.reference)
    np.testing.assert_array_equal(app.transfer_lines[1].get_ydata(), comp.candidate)
    assert '未实测' in app.transfer_lines[1].get_label()
    assert '299' in app.transfer_detail_text.get('1.0','end')
    assert '仅谱形' in app.transfer_axis.get_ylabel()
    app.transfer_alignment_sample.set('250')
    assert app.transfer_batch is None and not app.transfer_confirm.get()
    assert app.transfer_batches[-1] is batch
