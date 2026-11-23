"""Group comparisons must use all measured channels on one explicit common band."""
from dataclasses import replace
from pathlib import Path
import sys
import threading

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import five_color_reconstruction_tool as m
import calibration_groups as groups
from test_calibration_groups import write_group_files, load_groups, settle
from test_workbench_ui import workbench
from test_performance_workflow import pump


def measured_groups(tmp_path):
    return groups.calibration_groups(load_groups(write_group_files(tmp_path)))


def group_target(group, multiplier=1):
    samples = [s.spectrum for s in group.samples]
    return m.Spectrum(samples[0].wavelengths,
        sum(s.intensities for s in samples) * multiplier, '合成测试标准', 'mW/nm')


def test_exact_group_sum_matches_standard_and_shapes_do_not_hide_amplitude(tmp_path):
    recorded = measured_groups(tmp_path)
    target = group_target(recorded[6])
    comparison = groups.compare_groups_to_standard(m, recorded, target)
    assert len(comparison.groups) == 11 and all(not s.reason for s in comparison.groups)
    assert comparison.groups[6].overlap_percent == pytest.approx(100)
    assert comparison.groups[6].metrics.rmse == pytest.approx(0)
    assert max(comparison.groups, key=lambda s:s.overlap_percent).number == 7
    doubled = groups.compare_groups_to_standard(m, recorded, group_target(recorded[6],2)).groups[6]
    assert doubled.overlap_percent == pytest.approx(50)
    assert doubled.shape_overlap_percent == pytest.approx(100)
    assert doubled.metrics.relative_rmse_percent > 0
    assert doubled.shape_metrics.rmse == pytest.approx(0)
    assert not doubled.estimated.flags.writeable
    for score, group in zip(comparison.groups, recorded):
        np.testing.assert_allclose(score.estimated, sum(s.spectrum.intensities for s in group.samples))
    # Original measurements remain untouched.
    np.testing.assert_array_equal(target.intensities, group_target(recorded[6]).intensities)


def test_missing_units_dark_measurements_and_zero_reference(tmp_path):
    recorded = measured_groups(tmp_path)
    target = group_target(recorded[0])
    def alter(group, **changes):
        first = group.samples[0]
        return replace(group, samples=(replace(first, **changes), *group.samples[1:]))
    recorded = list(recorded)
    recorded[0] = alter(recorded[0], spectrum=None)
    recorded[1] = alter(recorded[1], spectrum=replace(recorded[1].samples[0].spectrum,unit=''))
    recorded[2] = alter(recorded[2], spectrum=replace(recorded[2].samples[0].spectrum,unit='mW/m2/nm'))
    recorded[3] = replace(recorded[3], samples=tuple(replace(s,spectrum=replace(s.spectrum,
        intensities=np.zeros_like(s.spectrum.intensities))) for s in recorded[3].samples))
    result = groups.compare_groups_to_standard(m, recorded, target).groups
    assert '缺测' in result[0].reason and result[0].metrics is None
    assert '单位未知' in result[1].reason
    assert '单位不一致' in result[2].reason
    assert result[3].overlap_percent == 0 and result[3].shape_overlap_percent == 0
    assert result[3].metrics is not None
    zero = groups.compare_groups_to_standard(m, recorded, replace(target,intensities=np.zeros(401)))
    assert all(s.metrics is None for s in zero.groups)
    unknown = groups.compare_groups_to_standard(m, recorded, replace(target,unit=''))
    assert all(s.metrics is None for s in unknown.groups)


def test_interpolation_common_band_and_gap_protection(tmp_path):
    recorded = list(measured_groups(tmp_path))
    target = group_target(recorded[4])
    group = recorded[-1]
    first = group.samples[0]
    # Unequal grids, shorter valid coverage; every group is evaluated on 400..750.
    grid = np.arange(400.,751.,2)
    shortened = m.Spectrum(grid,np.interp(grid,first.spectrum.wavelengths,first.spectrum.intensities),
                           unit=target.unit)
    recorded[-1] = replace(group,samples=(replace(first,spectrum=shortened),*group.samples[1:]))
    batch = groups.compare_groups_to_standard(m,recorded,target)
    assert all(s.wavelengths[0]==400 and s.wavelengths[-1]==750 for s in batch.groups)
    for score in batch.groups:
        np.testing.assert_array_equal(score.wavelengths,batch.groups[0].wavelengths)
    assert batch.groups[4].metrics.rmse == pytest.approx(0)
    mask = (grid<550) | (grid>600)
    gap = replace(shortened,wavelengths=grid[mask],intensities=shortened.intensities[mask])
    recorded[-1] = replace(group,samples=(replace(first,spectrum=gap),*group.samples[1:]))
    batch = groups.compare_groups_to_standard(m,recorded,target)
    assert '缺口' in batch.groups[-1].reason and batch.groups[-1].overlap_percent is None
    target_gap = replace(target,wavelengths=target.wavelengths[::100],intensities=target.intensities[::100])
    assert all(s.metrics is None for s in groups.compare_groups_to_standard(m,recorded,target_gap).groups)


def start_calibration(app,tmp_path):
    app.calibration_paths = write_group_files(tmp_path/'calibration')
    assert app._calibrate_async()
    pump(app,lambda:not app._busy)
    assert all(g.complete for g in app._calibration_groups)


def save_target(path,spectrum):
    np.savetxt(path,np.column_stack((spectrum.wavelengths,spectrum.intensities)),
        delimiter=',',header='波长(nm),mW/nm',comments='',encoding='utf-8')
    return str(path)


def test_standalone_comparison_switches_groups_and_views_without_reloading(workbench,tmp_path,monkeypatch):
    app = workbench
    app.combined_path.set('')
    start_calibration(app,tmp_path)
    curves = app.calibration
    target = group_target(app._calibration_groups[8])
    app.target_path.set(save_target(tmp_path/'new_standard.csv',target))
    assert app.calibration is curves and app.reconstruction is None
    app.calibration_group_tree.selection_set('9')
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert app._group_comparisons.groups[8].overlap_percent == pytest.approx(100)
    assert app.target_spectrum is app._group_comparisons.target
    assert sum(s.get_visible() for s in app.calibration_group_lines)==2
    assert '第9组' in app.group_table_note.get()
    assert '100.00%' in app.group_comparison_metrics.get()
    identities=tuple(map(id,app.calibration_group_lines))
    monkeypatch.setattr(m,'load_single_spectrum',lambda *a,**kw:pytest.fail('view rereads target'))
    monkeypatch.setattr(groups,'compare_groups_to_standard',lambda *a,**kw:pytest.fail('view recomputes'))
    for number in (1,11,5,9):
        app.calibration_group_tree.selection_set(str(number))
        app._draw_calibration_groups()
        np.testing.assert_array_equal(app.calibration_group_lines[1].get_ydata(),
                                       app._group_comparisons.groups[number-1].estimated)
    app.group_comparison_scale.set('归一化谱形')
    app._draw_calibration_groups()
    assert max(app.calibration_group_lines[0].get_ydata())==1
    assert max(app.calibration_group_lines[1].get_ydata())==1
    app.calibration_group_axis.set_xlim(500,600)
    app._toggle_theme(persist=False)
    assert app.calibration_group_axis.get_xlim()==(500.,600.)
    assert tuple(map(id,app.calibration_group_lines))==identities
    app.calibration_group_mode.set('按组查看 · 五路实测')
    app._draw_calibration_groups()
    assert sum(s.get_visible() for s in app.calibration_group_lines)==5
    assert not app._test_dialogs


def test_standard_settings_change_preserves_calibration_but_clears_old_comparison(workbench,tmp_path):
    app=workbench
    start_calibration(app,tmp_path)
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    curves=app.calibration
    app._open_group_standard_settings()
    app.settings_draft['target_file'].set('other.csv')
    assert app._apply_settings()
    assert app.calibration is curves and app._group_comparisons is None
    assert not any(s.get_visible() for s in app.calibration_group_lines)
    assert '55/55' in app.calibration_groups_summary.get()
    app.calibration_mapping_vars['red'].set('105,250')
    assert not app.calibration


def test_target_file_change_reopening_clears_comparison_not_calibration(workbench,tmp_path):
    app=workbench
    start_calibration(app,tmp_path)
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    curves=app.calibration
    Path(app.target_path.get()).write_text('changed',encoding='utf-8')
    app._show_details('calibration_groups')
    assert app._group_comparisons is None and app.calibration is curves
    assert '标准文件已改变' in app.group_comparison_metrics.get()
    assert not any(s.get_visible() for s in app.calibration_group_lines)


def test_missing_target_invalid_column_and_failed_comparison_clear_old_result(workbench,tmp_path):
    app=workbench
    start_calibration(app,tmp_path)
    original=app.target_path.get()
    app.target_path.set('')
    assert not app._compare_groups_async()
    assert '选择标准' in app.group_comparison_metrics.get()
    app.target_path.set(original)
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert app._group_comparisons is not None
    app.target_column_var.set('99')
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert app._group_comparisons is None
    assert not any(s.get_visible() for s in app.calibration_group_lines)
    assert app.calibration and app.group_comparison_metrics.get()
    assert not app._test_dialogs


def test_background_comparison_stale_target_discard(workbench,tmp_path,monkeypatch):
    app=workbench
    start_calibration(app,tmp_path)
    began,release=threading.Event(),threading.Event()
    compute=groups.compare_groups_to_standard
    main=threading.get_ident()
    def delayed(*args,**kwargs):
        assert threading.get_ident()!=main
        began.set()
        assert release.wait(10)
        return compute(*args,**kwargs)
    monkeypatch.setattr(groups,'compare_groups_to_standard',delayed)
    try:
        assert app._compare_groups_async()
        pump(app,began.is_set)
        assert app.group_compare_button.instate(['disabled'])
        app.target_path.set('changed.csv')
    finally:
        release.set()
        pump(app,lambda:not app._busy)
    assert app.calibration and app._group_comparisons is None
    assert '丢弃' in app.status_text.get()
    assert not app._test_dialogs


def test_explicit_reread_changed_standard_invalidates_old_fit_and_measurement(workbench,tmp_path):
    app=workbench
    app.calibration_paths=write_group_files(tmp_path/'reread')
    app._solve()
    app.measured_path.set(app.target_path.get())
    app._validate()
    assert app.validation is not None
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    curves=app.calibration
    new_target=group_target(app._calibration_groups[2])
    save_target(app.target_path.get(),new_target)
    # One explicit comparison click rereads even if the old standard changed.
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert app._group_comparisons.groups[2].overlap_percent == pytest.approx(100)
    assert app.reconstruction is None and app.validation is None
    assert app.calibration is curves
    assert app.report_button.instate(['disabled'])


def test_file_mutation_during_comparison_is_not_accepted(workbench,tmp_path,monkeypatch):
    app=workbench
    start_calibration(app,tmp_path)
    path=Path(app.target_path.get())
    compute=groups.compare_groups_to_standard
    def mutate(*args,**kwargs):
        result=compute(*args,**kwargs)
        path.write_text('changed during comparison',encoding='utf-8')
        return result
    monkeypatch.setattr(groups,'compare_groups_to_standard',mutate)
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert app._group_comparisons is None and app.calibration
    assert '改变' in app.group_comparison_metrics.get()
    assert not app._test_dialogs
