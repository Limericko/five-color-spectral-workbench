"""Continue imported work without losing lineage or accepting a stale new acquisition."""
from dataclasses import replace
from pathlib import Path
import sys
import threading

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import five_color_reconstruction_tool as api
import group_transfer as gt
import group_optimization as opt
import session_store as store
from calibration_groups import GROUP_CHANNELS
from group_measurement_report import select_measurements
from test_group_transfer import setup_ui, ANCHOR
from test_group_optimization import batch_case
from test_workbench_ui import workbench
from test_performance_workflow import pump


def write_measurement(path, spectrum):
    np.savetxt(path, np.column_stack((spectrum.wavelengths, spectrum.intensities)),
               delimiter=',', header='波长(nm),mW/nm', comments='', encoding='utf-8')
    return path


def import_history(app, tmp_path):
    source = setup_ui(app, tmp_path)
    app.transfer_measurement_path.set(str(source))
    for (key, _, _, _), value in zip(GROUP_CHANNELS, ANCHOR):
        app.transfer_actual_levels[key].set(str(value))
    assert app._record_transfer_measurement()
    pump(app, lambda: not app._busy)
    path = tmp_path/'original-backup.json'
    store.save_session(path, app._session_snapshot())
    assert app._restore_session(path)
    pump(app, lambda: not app._busy)
    assert app._transfer_historical
    return path


def resume(app, monkeypatch):
    monkeypatch.setattr('group_transfer_ui.messagebox.askyesno', lambda *a, **kw: True)
    assert app._continue_transfer()
    pump(app, lambda: not app._busy)
    assert not app._transfer_historical, app.transfer_status.get()
    assert app.transfer_record_button.instate(['!disabled'])
    assert app.transfer_refine_button.instate(
        ['!disabled'] if app.transfer_batch.mode == gt.MATLAB_MODE else ['disabled'])


def test_import_resume_append_report_and_reimport_without_old_csv(workbench, tmp_path, monkeypatch):
    app = workbench
    backup = import_history(app, tmp_path)
    original = backup.read_bytes()
    batch = app.transfer_batch
    first = app.transfer_records[0]
    new_path = write_measurement(tmp_path/'new-acquisition.csv', batch.anchor_measured)
    for source in batch.snapshots:
        Path(source.path).unlink()
    # No calibration reload is required; the selected batch carries its own model.
    app.calibration = {}
    resume(app, monkeypatch)
    assert app.transfer_batch is batch and len(app.transfer_batches) == 1
    assert app._transfer_active_batch is batch
    assert app.transfer_measurement_panel.winfo_manager()
    app._copy_transfer_levels()
    assert '650' in app.root.clipboard_get()
    app.transfer_tree.selection_set('4')
    app._select_transfer_group()
    assert all(not v.get() for v in app.transfer_actual_levels.values())
    actual = (1000, 410, 630, 175, 43)
    for (key, _, _, _), value in zip(GROUP_CHANNELS, actual):
        app.transfer_actual_levels[key].set(str(value))
    app.transfer_measurement_path.set(str(new_path))
    assert app._record_transfer_measurement()
    pump(app, lambda: not app._busy)
    assert len(app.transfer_records) == 2, app.transfer_status.get()
    new = app.transfer_records[-1]
    assert new.batch_id == batch.identity and new.actual_levels == actual
    assert new.comparison is not None and '续测' in new.note
    assert app.transfer_records[0] is first
    assert select_measurements(api, batch, app.transfer_records)[3].actual == actual
    app._save_session_now()
    pump(app, lambda: not app._session_writing)
    saved = store.load_session(app._session_path, api)
    assert len(saved['batches']) == 1 and len(saved['records']) == 2
    assert backup.read_bytes() == original
    assert app._restore_session(backup)
    pump(app, lambda: not app._busy)
    assert len(app.transfer_records) == 2  # Importing an older copy does not drop new work.
    assert app._transfer_historical and not app._uses_saved_transfer_reference()
    assert not app._test_dialogs


def test_resume_uses_selected_batch_settings_and_drafts(workbench, tmp_path, monkeypatch):
    app = workbench
    import_history(app, tmp_path)
    old = app.transfer_batch
    changed = replace(old, identity='other-batch', mode='归一化谱形',
                      anchor_levels=(651, 321, 511, 141, 34))
    app.transfer_batches.append(changed)
    app._refresh_transfer_history()
    app.transfer_batch_choice.current(1)
    app._select_transfer_batch()
    assert app.transfer_batch is changed
    app.transfer_actual_levels['orange'].set('777')
    resume(app, monkeypatch)
    assert app.transfer_mode.get() == changed.mode
    assert tuple(int(v.get()) for v in app.transfer_anchor_levels.values()) == changed.anchor_levels
    assert app.transfer_actual_levels['orange'].get() == '777'
    assert app.transfer_batch.identity == 'other-batch'
    app.transfer_batch_choice.current(0)
    app._select_transfer_batch()
    assert app._transfer_historical and app.transfer_record_button.instate(['disabled'])
    app.transfer_batch_choice.current(1)
    app._select_transfer_batch()
    assert not app._transfer_historical and app._uses_saved_transfer_reference()
    assert app.transfer_actual_levels['orange'].get() == '777'
    app.transfer_anchor_levels['orange'].set('652')
    assert app.transfer_batch is None and app._transfer_resumed_batch_id is None
    assert len(app.transfer_batches) == 2


def test_cancel_continue_keeps_history_readonly(workbench, tmp_path, monkeypatch):
    app = workbench
    import_history(app, tmp_path)
    batch = app.transfer_batch
    monkeypatch.setattr('group_transfer_ui.messagebox.askyesno', lambda *a, **kw: False)
    assert not app._continue_transfer()
    assert app.transfer_batch is batch and app._transfer_historical
    assert app.transfer_record_button.instate(['disabled'])
    assert not app._record_transfer_measurement()


def test_resume_still_rejects_new_file_changed_during_comparison(workbench, tmp_path, monkeypatch):
    app = workbench
    import_history(app, tmp_path)
    resume(app, monkeypatch)
    path = write_measurement(tmp_path/'new.csv', app.transfer_batch.anchor_measured)
    app.transfer_measurement_path.set(str(path))
    previous = len(app.transfer_records)
    compare = gt.compare_spectra
    def changed(*args, **kwargs):
        result = compare(*args, **kwargs)
        path.write_text('changed acquisition', encoding='utf-8')
        return result
    monkeypatch.setattr(gt, 'compare_spectra', changed)
    assert app._record_transfer_measurement()
    pump(app, lambda: not app._busy)
    assert len(app.transfer_records) == previous
    assert '改变' in app.transfer_status.get()


def test_edit_during_resume_discards_pending_activation(workbench, tmp_path, monkeypatch):
    app = workbench
    import_history(app, tmp_path)
    began, release = threading.Event(), threading.Event()
    validate = gt.validate_saved_reference
    def delayed(*args):
        began.set()
        assert release.wait(10)
        return validate(*args)
    monkeypatch.setattr(gt, 'validate_saved_reference', delayed)
    monkeypatch.setattr('group_transfer_ui.messagebox.askyesno', lambda *a, **kw: True)
    try:
        assert app._continue_transfer()
        pump(app, began.is_set)
        app.transfer_anchor_levels['orange'].set('651')
    finally:
        release.set()
        pump(app, lambda: not app._busy)
    assert app._transfer_active_batch is None and app._transfer_resumed_batch_id is None
    assert app.transfer_record_button.instate(['disabled'])
    assert '丢弃' in app.status_text.get()


def test_refine_resumed_fixed_a_from_saved_measurement_with_missing_sources(workbench, tmp_path, monkeypatch):
    app = workbench
    import_history(app, tmp_path)
    fixed = batch_case(tmp_path/'fixed', method=opt.FIXED_A)
    app.transfer_batches.append(fixed)
    app._refresh_transfer_history()
    app.transfer_batch_choice.current(1)
    app._select_transfer_batch()
    for source in fixed.snapshots:
        Path(source.path).unlink()
    resume(app, monkeypatch)
    assert app.transfer_method.get() == opt.FIXED_A
    assert app._refine_transfer()
    pump(app, lambda: not app._busy)
    assert app.transfer_batch.identity == fixed.identity
    assert app._uses_saved_transfer_reference()
    result = app.transfer_batch.refinements[-1]
    assert result.suggested_levels[0] == fixed.anchor_levels[0]
    assert '快照' in result.notes[-1]
    assert app.transfer_records[0].batch_id != fixed.identity
    assert not app._test_dialogs


def test_saved_reference_does_not_disable_default_file_guards(tmp_path):
    fixed = batch_case(tmp_path, method=opt.FIXED_A)
    path = write_measurement(tmp_path/'new.csv', fixed.anchor_measured)
    measured = api.load_single_spectrum(path, visible_only=False)
    for source in fixed.snapshots:
        Path(source.path).unlink()
    gt.validate_saved_reference(api, fixed)
    with pytest.raises(ValueError, match='无法读取'):
        gt.record_measurement(api, fixed, 3, measured, fixed.anchor_levels)
    with pytest.raises(ValueError, match='无法读取'):
        opt.refine_measurement(api, fixed, 3, measured, fixed.anchor_levels)
    continued = gt.record_measurement(api, fixed, 3, measured, fixed.anchor_levels,
                                     use_saved_reference=True)
    assert continued.comparison.overlap == pytest.approx(100)
    path.write_text('replaced', encoding='utf-8')
    with pytest.raises(ValueError, match='改变'):
        gt.record_measurement(api, fixed, 3, measured, fixed.anchor_levels,
                              use_saved_reference=True)
