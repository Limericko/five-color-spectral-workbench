"""Transfer groups by measured response, not by reusing reference PWM."""
import csv
import json
from dataclasses import replace
from pathlib import Path
import sys
import threading

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import five_color_reconstruction_tool as m
import group_transfer as gt
import group_transfer_ui as ui
from calibration_groups import GROUP_CHANNELS
from test_calibration_groups import write_group_files, load_groups
from test_group_standard_comparison import start_calibration
from test_workbench_ui import workbench
from test_performance_workflow import pump

REFERENCE = tuple(x[3][2] for x in GROUP_CHANNELS)
ANCHOR = (650, 320, 510, 140, 33)


def setup_curves(tmp_path, nonlinear=False):
    curves = load_groups(write_group_files(tmp_path/'calibration', reverse=True))
    if nonlinear:
        for key, curve in tuple(curves.items()):
            spectra = tuple(replace(s, intensities=s.intensities*p/max(curve.column_levels))
                            for p, s in zip(curve.column_levels, curve.spectra))
            curves[key] = replace(curve, spectra=spectra, points=tuple(sorted(
                (p, float(max(s.intensities))) for p, s in zip(curve.column_levels, spectra))))
    return curves


def make_batch(curves, actual=ANCHOR, mode='原始强度'):
    measured = gt.model_spectrum(m, curves, actual)
    return gt.predict_groups(m, curves, measured, measured, actual, mode=mode, confirmed=True)


def test_anchor_is_exact_actual_and_other_groups_use_nonlinear_response_not_pwm_ratio(tmp_path):
    curves = setup_curves(tmp_path, nonlinear=True)
    batch = make_batch(curves)
    assert tuple(c.suggested for c in batch.groups[2].channels) == ANCHOR
    assert batch.anchor_comparison.overlap == pytest.approx(100)
    differs_from_linear_pwm = False
    for index, group in enumerate(batch.groups):
        if index == 2:
            continue
        for i, c in enumerate(group.channels):
            pwm, peaks = np.array(curves[c.key].points).T
            desired = np.interp(ANCHOR[i], pwm, peaks)*GROUP_CHANNELS[i][3][index]/REFERENCE[i]
            assert c.desired_peak == pytest.approx(desired)
            if c.suggested is not None:
                position = np.interp(desired, peaks, pwm)
                candidates = {int(np.floor(position)), int(np.ceil(position))}
                expected = min(candidates, key=lambda p: (abs(np.interp(p, pwm, peaks)-desired), p))
                assert c.suggested == expected
                if c.suggested != round(ANCHOR[i]*c.ratio):
                    differs_from_linear_pwm = True
    assert differs_from_linear_pwm
    assert batch.groups[3].predicted is not None
    assert not batch.groups[3].predicted.intensities.flags.writeable
    assert batch.groups[3].predicted.name.startswith('单路叠加模型')


def test_snapshot_isolation_and_no_fake_standards(tmp_path):
    curves = setup_curves(tmp_path)
    batch = make_batch(curves)
    saved = batch.curves[0][1].spectra[0].intensities.copy()
    old = curves['orange']
    curves['orange'] = replace(old, spectra=(replace(old.spectra[0],
        intensities=np.zeros_like(saved)), *old.spectra[1:]))
    np.testing.assert_array_equal(batch.curves[0][1].spectra[0].intensities, saved)
    assert len(batch.groups) == 11
    assert all(not hasattr(g, 'standard') for g in batch.groups)
    assert batch.standard is not batch.anchor_measured


def test_response_reversal_keeps_anchor_but_never_invents_blue_suggestions(tmp_path):
    curves = setup_curves(tmp_path)
    curve = curves['blue']
    curves['blue'] = replace(curve, response_error='PWM18到99响应回退')
    batch = make_batch(curves)
    for group in batch.groups:
        blue = next(c for c in group.channels if c.key == 'blue')
        if group.number == 3:
            assert blue.suggested == ANCHOR[3]
        else:
            assert blue.suggested is None and '回退' in blue.note
            assert group.predicted is None
    assert batch.groups[2].complete


def test_plateau_and_outside_range_remain_unavailable_not_clamped(tmp_path):
    curves = setup_curves(tmp_path)
    orange = curves['orange']
    constant = tuple((p, 1.0) for p, _ in orange.points)
    curves['orange'] = replace(orange, points=constant)
    c = gt._channel_suggestion(m, curves['orange'], 'orange', 'A', 718, 650, 1)
    assert c.suggested is None and '平台' in c.note
    c = gt._channel_suggestion(m, orange, 'orange', 'A', 4095, 4000, 4095/718)
    assert c.suggested is None and '超出' in c.note
    c = gt._channel_suggestion(m, orange, 'orange', 'A', 173, 173, 173/718)
    assert c.suggested is None and '超出' in c.note
    c = gt._channel_suggestion(m, orange, 'orange', 'A', 173, 0, 173/718)
    assert c.suggested is None and '关闭' in c.note


@pytest.mark.parametrize('actual', [('', 1, 2, 3, 4), (-1, 1, 2, 3, 4),
                                   (4096, 1, 2, 3, 4), (True, 1, 2, 3, 4), (1.5, 1, 2, 3, 4)])
def test_actual_inputs_are_not_guessed(actual):
    with pytest.raises(ValueError):
        gt.parse_levels(actual)


def test_explicit_confirm_missing_curves_and_dark_anchor_rejected(tmp_path):
    curves = setup_curves(tmp_path)
    spectrum = gt.model_spectrum(m, curves, ANCHOR)
    with pytest.raises(ValueError, match='确认'):
        gt.predict_groups(m, curves, spectrum, spectrum, ANCHOR, mode='原始强度')
    with pytest.raises(ValueError, match='五路'):
        gt.predict_groups(m, {}, spectrum, spectrum, ANCHOR, mode='原始强度', confirmed=True)
    with pytest.raises(ValueError, match='全为0'):
        gt.predict_groups(m, curves, spectrum, spectrum, (0,)*5, mode='原始强度', confirmed=True)
    dark = replace(spectrum, intensities=spectrum.intensities*0)
    with pytest.raises(ValueError, match='全零'):
        gt.predict_groups(m, curves, spectrum, dark, ANCHOR, mode='原始强度', confirmed=True)


def test_matching_basis_is_explicit_and_never_converts_units(tmp_path):
    curves = setup_curves(tmp_path)
    measured = gt.model_spectrum(m, curves, ANCHOR)
    target = replace(measured, intensities=measured.intensities*2, unit='W/nm')
    with pytest.raises(ValueError, match='同单位'):
        gt.predict_groups(m, curves, target, measured, ANCHOR, mode='原始强度', confirmed=True)
    numeric = gt.predict_groups(m, curves, target, measured, ANCHOR, mode='仅数值', confirmed=True)
    shape = gt.predict_groups(m, curves, target, measured, ANCHOR, mode='归一化谱形', confirmed=True)
    assert numeric.anchor_comparison.overlap == pytest.approx(50)
    assert shape.anchor_comparison.overlap == pytest.approx(100)
    assert target.unit == 'W/nm'
    assert [tuple(c.suggested for c in g.channels) for g in numeric.groups] == [
        tuple(c.suggested for c in g.channels) for g in shape.groups]


def test_model_does_not_extrapolate_and_comparison_rejects_sampling_gaps(tmp_path):
    curves = setup_curves(tmp_path)
    with pytest.raises(ValueError, match='超出'):
        gt.model_spectrum(m, curves, (1, *ANCHOR[1:]))
    spectrum = gt.model_spectrum(m, curves, ANCHOR)
    mask = (spectrum.wavelengths < 550) | (spectrum.wavelengths > 600)
    gap = replace(spectrum, wavelengths=spectrum.wavelengths[mask], intensities=spectrum.intensities[mask])
    with pytest.raises(ValueError, match='缺口'):
        gt.compare_spectra(m, spectrum, gap, '原始强度', 'reference')


def test_records_keep_actual_separate_and_only_group3_has_true_standard(tmp_path):
    batch = make_batch(setup_curves(tmp_path))
    group = batch.groups[3]
    levels = tuple(c.suggested for c in group.channels)
    record = gt.record_measurement(m, batch, 4, group.predicted, levels)
    assert record.comparison.overlap == pytest.approx(100)
    assert '模型' in record.comparison.reference_name and '不是标准' in record.note
    assert record.follows_suggestion
    altered = gt.record_measurement(m, batch, 4, group.predicted, (levels[0]+1, *levels[1:]))
    assert not altered.follows_suggestion and '实际档位与建议不同' in altered.note
    assert tuple(c.suggested for c in group.channels) == levels
    anchor = gt.record_measurement(m, batch, 3, batch.anchor_measured, ANCHOR)
    assert anchor.comparison.reference_name == '真实标准第3组'
    assert anchor.actual_levels == ANCHOR


def test_incomplete_group_measurement_can_be_saved_without_fake_score(tmp_path):
    curves = setup_curves(tmp_path)
    curves['blue'] = replace(curves['blue'], response_error='回退')
    batch = make_batch(curves)
    record = gt.record_measurement(m, batch, 1, batch.anchor_measured, ANCHOR)
    assert record.comparison is None and not record.follows_suggestion
    assert '缺少完整预测' in record.note


def test_stale_input_blocks_new_records_but_history_exports_frozen_spectra(tmp_path):
    batch = make_batch(setup_curves(tmp_path))
    record = gt.record_measurement(m, batch, 3, batch.anchor_measured, ANCHOR)
    Path(batch.snapshots[0].path).write_text('changed calibration', encoding='utf-8')
    with pytest.raises(ValueError, match='改变'):
        gt.record_measurement(m, batch, 3, batch.anchor_measured, ANCHOR)
    output = gt.export_transfer_session(tmp_path/'exports', (batch,), (record,), active_id=None)
    info = json.loads((output/'完整记录.json').read_text(encoding='utf-8'))['batches'][0]
    assert info['historical'] and '历史快照' in info['input_status']
    assert info['measurements'][0]['actual_levels'] == list(ANCHOR)
    assert [c['alias'] for c in info['groups'][2]['channels']] == ['A', 'R', 'G', 'B', 'UV']
    aliases = ['R', 'A', 'G', 'B', 'UV']
    levels = ['320', '650', '510', '140', '33']
    loaded = m.load_single_spectrum(output/'批次01'/'第03组匹配基准实测.csv')
    np.testing.assert_array_equal(loaded.intensities, batch.anchor_measured.intensities)
    assert [(k,v) for k,v in loaded.metadata if k in aliases] == list(zip(aliases, levels))
    assert (output/'导出状态.txt').read_text(encoding='utf-8').startswith('导出完成')
    with (output/'批次01'/'十一组建议档位.csv').open(encoding='utf-8-sig') as handle:
        rows = list(csv.reader(handle))
        assert len(rows) == 56
        assert [(r[1], r[6]) for r in rows if r[0] == '3'] == list(zip(aliases, levels))
    with (output/'批次01'/'十一组建议汇总.csv').open(encoding='utf-8-sig') as handle:
        rows = list(csv.reader(handle))
        assert rows[0][1:11] == [a+s for s in ('建议PWM', '标准参考PWM') for a in aliases]
        assert len(rows) == 12 and rows[3][1:11] == levels + ['338', '718', '543', '151', '37']
    with (output/'批次01'/'逐组实测记录.csv').open(encoding='utf-8-sig') as handle:
        header, actual = csv.reader(handle)
        assert header[3:8] == [a+'实际' for a in aliases] and actual[3:8] == levels
    lines = (output/'批次01'/'十一组建议数组.m').read_text(encoding='utf-8').splitlines()
    assert 'R/A/G/B/UV' in lines[0]
    arrays = [line.removesuffix('];').split(' = [') for line in lines if not line.startswith('%')]
    assert [(name, values.split(', ')[2]) for name, values in arrays] == list(
        zip(('bb_r', 'aa', 'bb_g', 'bb_b', 'bb_uv'), levels))
    assert not list((tmp_path/'exports').glob('.group_transfer_*'))


def setup_ui(app, tmp_path):
    start_calibration(app, tmp_path)
    app._show_group_transfer()
    # Existing tests cover the legacy contract; the new default has separate tests.
    from group_optimization import LEGACY
    app.transfer_method.set(LEGACY)
    measured = gt.model_spectrum(m, app.calibration, ANCHOR)
    path = tmp_path/'anchor.csv'
    np.savetxt(path, np.column_stack((measured.wavelengths, measured.intensities)),
               delimiter=',', header='波长(nm),mW/nm', comments='', encoding='utf-8')
    app.transfer_standard_path.set(str(path))
    app.transfer_anchor_path.set(str(path))
    for (key, _, _, _), value in zip(GROUP_CHANNELS, ANCHOR):
        app.transfer_anchor_levels[key].set(str(value))
    app.transfer_confirm.set(True)
    assert app._generate_transfer()
    pump(app, lambda: not app._busy)
    assert app.transfer_batch is not None, app.transfer_status.get()
    return path


def test_ui_workflow_never_copies_suggestions_to_actual_and_preserves_history(workbench, tmp_path, monkeypatch):
    app = workbench
    path = setup_ui(app, tmp_path)
    assert app._transfer_selected == 3
    assert all(not v.get() for v in app.transfer_actual_levels.values())
    batch = app.transfer_batch
    assert tuple(c.suggested for c in batch.groups[2].channels) == ANCHOR
    assert not app._record_transfer_measurement()
    app.transfer_measurement_path.set(str(path))
    for (key, _, _, _), value in zip(GROUP_CHANNELS, ANCHOR):
        app.transfer_actual_levels[key].set(str(value))
    assert app._record_transfer_measurement()
    pump(app, lambda: not app._busy)
    assert len(app.transfer_records) == 1
    app.transfer_tree.selection_set('4')
    app._select_transfer_group()
    assert all(not v.get() for v in app.transfer_actual_levels.values())
    app.transfer_tree.selection_set('3')
    app._select_transfer_group()
    assert tuple(int(v.get()) for v in app.transfer_actual_levels.values()) == ANCHOR
    app._toggle_theme(persist=False)
    app.transfer_anchor_levels['orange'].set('651')
    assert app.transfer_batch is None and not app.transfer_confirm.get()
    assert len(app.transfer_batches) == 1 and len(app.transfer_records) == 1
    assert app.transfer_record_button.instate(['disabled'])
    assert app.transfer_export_button.instate(['!disabled'])
    monkeypatch.setattr(ui.filedialog, 'askdirectory', lambda **kw: str(tmp_path/'exports'))
    assert app._export_transfer()
    pump(app, lambda: not app._busy)
    assert len(list((tmp_path/'exports').glob('*/完整记录.json'))) == 1
    assert not app._test_dialogs


def test_ui_background_baseline_edit_roundtrip_discards_old_batch(workbench, tmp_path, monkeypatch):
    app = workbench
    setup_ui(app, tmp_path)
    started, release = threading.Event(), threading.Event()
    predict = gt.predict_groups
    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return predict(*args, **kwargs)
    monkeypatch.setattr(gt, 'predict_groups', delayed)
    app.transfer_confirm.set(True)
    try:
        assert app._generate_transfer()
        pump(app, started.is_set)
        app.transfer_anchor_levels['orange'].set('651')
        app.transfer_anchor_levels['orange'].set('650')
        app.transfer_confirm.set(True)
    finally:
        release.set()
        pump(app, lambda: not app._busy)
    assert app.transfer_batch is None and len(app.transfer_batches) == 1
    assert '丢弃' in app.status_text.get()


def test_ui_calibration_edit_invalidates_but_main_actual_edit_does_not_rewrite_anchor(workbench, tmp_path):
    app = workbench
    setup_ui(app, tmp_path)
    batch = app.transfer_batch
    app.actual_level_vars['orange'].set('900')
    assert app.transfer_batch is batch and app.transfer_anchor_levels['orange'].get() == '650'
    app.calibration_mapping_vars['orange'].set('1,2,3')
    assert app.transfer_batch is None
    assert len(app.transfer_batches) == 1
    assert not app._test_dialogs


def test_ui_revoking_confirmation_and_stale_source_preserve_archivable_history(workbench, tmp_path):
    app = workbench
    path = setup_ui(app, tmp_path)
    app.transfer_confirm.set(False)
    assert app.transfer_batch is None
    assert app.transfer_record_button.instate(['disabled'])
    app.transfer_confirm.set(True)
    assert app._generate_transfer()
    pump(app, lambda: not app._busy)
    path.write_text('source replaced', encoding='utf-8')
    assert not app._ensure_transfer_current()
    assert app.transfer_batch is None and len(app.transfer_batches) == 2


def test_ui_measurement_roundtrip_edit_discards_worker(workbench, tmp_path, monkeypatch):
    app = workbench
    path = setup_ui(app, tmp_path)
    app.transfer_measurement_path.set(str(path))
    for (key, _, _, _), value in zip(GROUP_CHANNELS, ANCHOR):
        app.transfer_actual_levels[key].set(str(value))
    began, release = threading.Event(), threading.Event()
    record = gt.record_measurement
    def delayed(*args, **kwargs):
        began.set()
        assert release.wait(10)
        return record(*args, **kwargs)
    monkeypatch.setattr(gt, 'record_measurement', delayed)
    try:
        assert app._record_transfer_measurement()
        pump(app, began.is_set)
        app.transfer_actual_levels['orange'].set('651')
        app.transfer_actual_levels['orange'].set('650')
    finally:
        release.set()
        pump(app, lambda: not app._busy)
    assert not app.transfer_records
    assert '丢弃' in app.status_text.get()


def test_ui_exit_flushes_session_before_destroy(workbench, tmp_path, monkeypatch):
    app = workbench
    setup_ui(app, tmp_path)
    destroyed = []
    with monkeypatch.context() as patch:
        patch.setattr(app.root, 'destroy', lambda: destroyed.append(True))
        app._close_with_transfer_records()
        assert app.root.winfo_exists() and app.transfer_batches
        pump(app, lambda: bool(destroyed))
    from session_store import load_session
    restored = load_session(app._session_path, m)
    assert restored['batches'][0].identity == app.transfer_batches[0].identity


def test_export_failure_does_not_publish_partial_session(tmp_path, monkeypatch):
    batch = make_batch(setup_curves(tmp_path))
    def denied(*args, **kwargs):
        raise PermissionError('destination locked')
    monkeypatch.setattr(Path, 'replace', denied)
    with pytest.raises(PermissionError):
        gt.export_transfer_session(tmp_path/'exports', (batch,), ())
    assert not list((tmp_path/'exports').iterdir())


def test_ui_confirmation_roundtrip_during_first_active_generation_discards(workbench, tmp_path, monkeypatch):
    app = workbench
    setup_ui(app, tmp_path)
    app.transfer_confirm.set(False)
    app.transfer_confirm.set(True)
    started, release = threading.Event(), threading.Event()
    predict = gt.predict_groups
    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return predict(*args, **kwargs)
    monkeypatch.setattr(gt, 'predict_groups', delayed)
    try:
        assert app._generate_transfer()
        pump(app, started.is_set)
        app.transfer_confirm.set(False)
        app.transfer_confirm.set(True)
    finally:
        release.set()
        pump(app, lambda: not app._busy)
    assert app.transfer_batch is None and len(app.transfer_batches) == 1


def test_ui_shape_plot_uses_scored_band_and_theme_preserves_zoom(workbench, tmp_path):
    app = workbench
    setup_ui(app, tmp_path)
    app.transfer_mode.set('归一化谱形')
    app.transfer_confirm.set(True)
    assert app._generate_transfer()
    pump(app, lambda: not app._busy)
    comparison = app.transfer_batch.anchor_comparison
    np.testing.assert_array_equal(app.transfer_lines[0].get_ydata(), comparison.reference)
    np.testing.assert_array_equal(app.transfer_lines[1].get_ydata(), comparison.candidate)
    app.transfer_axis.set_xlim(500, 600)
    app._toggle_theme(persist=False)
    assert app.transfer_axis.get_xlim() == (500., 600.)
