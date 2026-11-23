"""Explicit numeric comparison shares one config flag and preserves raw data."""
from dataclasses import replace
from pathlib import Path
import sys
import threading

import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import five_color_reconstruction_tool as m
import calibration_groups as groups
from test_group_standard_comparison import measured_groups, group_target, start_calibration
from test_workbench_ui import workbench
from test_performance_workflow import pump


@pytest.mark.parametrize('unit',['mW/m2/nm','W/nm',''])
def test_numeric_mode_explicitly_ignores_labels_but_never_converts(tmp_path,unit):
    recorded=measured_groups(tmp_path)
    target=replace(group_target(recorded[6]),unit=unit)
    strict=groups.compare_groups_to_standard(m,recorded,target)
    assert not strict.numeric_only and all(s.metrics is None for s in strict.groups)
    numeric=groups.compare_groups_to_standard(m,recorded,target,allow_unit_mismatch=True)
    assert numeric.numeric_only and numeric.target is target
    assert all(not s.reason for s in numeric.groups)
    match=numeric.groups[6]
    assert match.overlap_percent==pytest.approx(100) and match.metrics.rmse==pytest.approx(0)
    assert target.unit==unit
    known_unit=groups.compare_groups_to_standard(m,recorded,replace(target,unit='mW/nm'))
    for group,score,baseline in zip(recorded,numeric.groups,known_unit.groups):
        # Same numerical path is exactly unchanged; independent addition order can
        # differ by machine precision (the source array values remain immutable).
        np.testing.assert_array_equal(score.estimated,baseline.estimated)
        np.testing.assert_allclose(score.estimated,sum(s.spectrum.intensities for s in group.samples),
                                   rtol=1e-14,atol=0)
        assert all(s.spectrum.unit=='mW/nm' for s in group.samples)
        assert not score.estimated.flags.writeable
    # Changing values, unlike changing labels, must change the raw score.
    doubled=groups.compare_groups_to_standard(m,recorded,replace(target,intensities=target.intensities*2),
                                              allow_unit_mismatch=True).groups[6]
    assert doubled.overlap_percent==pytest.approx(50)
    assert doubled.shape_overlap_percent==pytest.approx(100)


def test_same_unit_numeric_flag_does_not_change_metrics(tmp_path):
    recorded=measured_groups(tmp_path)
    target=group_target(recorded[3])
    strict=groups.compare_groups_to_standard(m,recorded,target)
    numeric=groups.compare_groups_to_standard(m,recorded,target,allow_unit_mismatch=True)
    for a,b in zip(strict.groups,numeric.groups):
        assert a.metrics==b.metrics
        assert a.shape_metrics==b.shape_metrics
        assert a.overlap_percent==b.overlap_percent


def test_numeric_mode_accepts_mixed_units_but_keeps_missing_gap_and_zero_protections(tmp_path):
    recorded=list(measured_groups(tmp_path))
    target=group_target(recorded[0])
    def alter(index,spectrum):
        group=recorded[index]
        recorded[index]=replace(group,samples=(replace(group.samples[0],spectrum=spectrum),
                                               *group.samples[1:]))
    altered=replace(recorded[0].samples[0].spectrum,unit='counts/a.u.')
    alter(0,altered)
    alter(1,None)
    s=recorded[2].samples[0].spectrum
    mask=(s.wavelengths<550)|(s.wavelengths>600)
    alter(2,replace(s,wavelengths=s.wavelengths[mask],intensities=s.intensities[mask]))
    numeric=groups.compare_groups_to_standard(m,recorded,target,allow_unit_mismatch=True)
    assert numeric.groups[0].overlap_percent==pytest.approx(100)
    assert recorded[0].samples[0].spectrum is altered
    assert '缺测' in numeric.groups[1].reason
    assert '缺口' in numeric.groups[2].reason
    zero=replace(target,intensities=np.zeros_like(target.intensities))
    assert all(s.metrics is None for s in groups.compare_groups_to_standard(
        m,recorded,zero,allow_unit_mismatch=True).groups)


def mismatched_target(app):
    path=Path(app.target_path.get())
    path.write_text(path.read_text(encoding='utf-8').replace('mW/nm','W/nm'),encoding='utf-8')
    return path


def test_direct_checkbox_shared_with_settings_keeps_55_spectra_and_labels_saved_figure(workbench,tmp_path):
    app=workbench
    start_calibration(app,tmp_path)
    mismatched_target(app)
    assert not app.allow_unit_mismatch_var.get()
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert all(s.metrics is None for s in app._group_comparisons.groups)
    assert '仅比较数值' in app.group_comparison_metrics.get()
    curves,snapshots=app.calibration,app._calibration_snapshots
    app.group_numeric_check.invoke()
    assert app.allow_unit_mismatch_var.get()
    assert app._group_comparisons is None and app.calibration is curves
    assert app._calibration_snapshots is snapshots
    assert not any(line.get_visible() for line in app.calibration_group_lines)
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert app._group_comparisons.numeric_only
    assert all(not s.reason for s in app._group_comparisons.groups)
    assert '数值面积' in app.group_comparison_metrics.get()
    assert '原单位：标准 W/nm；五路 mW/nm' in app.calibration_group_note.get()
    assert app.calibration_group_axis.get_ylabel()=='原始数值（未换算）'
    assert '仅数值' in app.calibration_group_figure._suptitle.get_text()
    assert '当前数值最接近' in app.group_table_note.get()
    assert app.calibration_group_tree.heading('overlap')['text']=='数值重合 % ↑'
    app._show_settings()
    assert app.settings_draft['allow_unit_mismatch'].get()
    app.settings_draft['allow_unit_mismatch'].set(False)
    previous=app._group_comparisons
    app._cancel_settings()
    assert app._group_comparisons is previous and app.allow_unit_mismatch_var.get()
    app.group_comparison_scale.set('归一化谱形')
    app._draw_calibration_groups()
    assert max(app.calibration_group_lines[0].get_ydata())==1
    assert '仅数值' in app.calibration_group_figure._suptitle.get_text()
    app.calibration_group_figure.savefig(tmp_path/'numeric.png')
    assert (tmp_path/'numeric.png').stat().st_size>1000
    app.group_numeric_check.invoke()
    assert app._group_comparisons is None and not app.allow_unit_mismatch_var.get()
    assert not any(line.get_visible() for line in app.calibration_group_lines)
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert not app._group_comparisons.numeric_only
    assert all(s.metrics is None for s in app._group_comparisons.groups)
    assert app.calibration is curves and not app._test_dialogs


def test_settings_mode_change_clears_fit_and_report_but_retains_recorded_spectra(workbench,tmp_path):
    app=workbench
    from test_calibration_groups import write_group_files
    app.calibration_paths=write_group_files(tmp_path/'inputs')
    app._solve()
    app.measured_path.set(app.target_path.get())
    app._validate()
    assert app.validation is not None
    curves=app.calibration
    app._show_settings()
    app.settings_draft['allow_unit_mismatch'].set(True)
    assert app._apply_settings()
    assert app.allow_unit_mismatch_var.get() and app.calibration is curves
    assert app.reconstruction is None and app.validation is None
    assert app.report_button.instate(['disabled'])
    assert '55/55' in app.calibration_groups_summary.get()
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert app._group_comparisons.numeric_only
    assert not app._test_dialogs


def test_mode_toggle_round_trip_discards_worker_even_when_flag_matches_again(workbench,tmp_path,monkeypatch):
    app=workbench
    start_calibration(app,tmp_path)
    started,release=threading.Event(),threading.Event()
    compute=groups.compare_groups_to_standard
    def controlled(*args,**kwargs):
        started.set()
        assert release.wait(10)
        return compute(*args,**kwargs)
    monkeypatch.setattr(groups,'compare_groups_to_standard',controlled)
    try:
        assert app._compare_groups_async()
        pump(app,started.is_set)
        app.group_numeric_check.invoke()
        app.group_numeric_check.invoke()
        assert not app.allow_unit_mismatch_var.get()
    finally:
        release.set()
        pump(app,lambda:not app._busy)
    assert app._group_comparisons is None and app.calibration
    assert '丢弃' in app.status_text.get()
    assert not app._test_dialogs
