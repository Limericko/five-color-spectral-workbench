"""Release-independent startup, explicit backup/import, and legacy export archives."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import threading

import numpy as np
import pytest

import five_color_reconstruction_tool as api
import session_import as imports
import session_store as store
import group_transfer as gt
import group_optimization as opt
from test_group_transfer import setup_ui
from test_group_optimization import batch_case
from test_workbench_ui import workbench
from test_performance_workflow import pump


def test_import_legacy_archive_preserves_fixed_a_actuals_and_spectra(workbench,tmp_path):
    app=workbench
    batch=batch_case(tmp_path,method=opt.FIXED_A)
    r=gt.record_measurement(api,batch,11,batch.anchor_measured,(4095,870,1400,440,95))
    step=opt.refine_measurement(api,batch,3,batch.anchor_measured,batch.anchor_levels)
    batch=replace(batch,refinements=(step,))
    output=gt.export_transfer_session(tmp_path/'exports',(batch,),(r,))
    file=output/'完整记录.json'
    original=file.read_bytes()
    state=imports.load_record(file,api,app._session_initial_inputs)
    imported=state['batches'][0]
    assert imported.optimization.fixed_orange==batch.optimization.fixed_orange
    assert imported.groups[-1].channels==batch.groups[-1].channels
    assert imported.refinements[0].suggested_levels==step.suggested_levels
    assert state['records'][0].actual_levels==r.actual_levels
    assert state['drafts'][batch.identity][11][2]==tuple(map(str,r.actual_levels))
    np.testing.assert_array_equal(imported.standard.intensities,batch.standard.intensities)
    np.testing.assert_array_equal(imported.curves[0][1].spectra[0].intensities,
                                  batch.curves[0][1].spectra[0].intensities)
    assert state['inputs']['transfer_method']==opt.FIXED_A
    assert file.read_bytes()==original
    # UI restores archived snapshots even if the source spectra files have gone.
    for snapshot in batch.snapshots:
        Path(snapshot.path).unlink()
    assert app._restore_session(file)
    pump(app,lambda:not app._busy)
    assert app.transfer_batch.identity==batch.identity
    assert app._transfer_historical
    app.transfer_tree.selection_set('11')
    app._select_transfer_group()
    assert app.transfer_actual_levels['orange'].get()=='4095'
    assert app.transfer_report_button.instate(['!disabled'])
    assert app._restore_session(file)
    pump(app,lambda:not app._busy)
    assert len(app.transfer_batches)==1 and len(app.transfer_records)==1
    assert not app._test_dialogs


def test_archive_old_ratio_and_corrupt_data_handled(workbench,tmp_path):
    app=workbench
    setup_ui(app,tmp_path)
    batch=app.transfer_batch
    exported=gt.export_transfer_session(tmp_path/'exports',(batch,),())
    file=exported/'完整记录.json'
    doc=json.loads(file.read_text(encoding='utf-8'))
    # Older pre-optimization exports did not have tuning metadata.
    doc['batches'][0].pop('optimization')
    doc['batches'][0].pop('refinements')
    for group in doc['batches'][0]['groups']:
        group.pop('optimization')
    file.write_text(json.dumps(doc),encoding='utf-8')
    state=imports.load_record(file,api,app._session_initial_inputs)
    assert state['inputs']['transfer_method']==opt.LEGACY
    assert state['batches'][0].optimization is None
    doc['batches'][0]['groups'][0]['channels'][0]['suggested']=9999
    file.write_text(json.dumps(doc),encoding='utf-8')
    with pytest.raises(ValueError):
        imports.load_record(file,api,app._session_initial_inputs)
    file.write_text('{"unrelated":true}',encoding='utf-8')
    with pytest.raises(ValueError,match='完整记录'):
        imports.load_record(file,api,app._session_initial_inputs)


def test_backup_import_restores_inputs_and_drafts_without_retyping(workbench,tmp_path,monkeypatch):
    app=workbench
    setup_ui(app,tmp_path)
    app.transfer_actual_levels['orange'].set('123')
    app.transfer_measurement_path.set('draft.csv')
    app.actual_level_vars['red'].set('987')
    app._show_session_center()
    backup=tmp_path/'user-backup.json'
    monkeypatch.setattr('session_ui.filedialog.asksaveasfilename',lambda **kw:str(backup))
    assert app._backup_session()
    pump(app,lambda:not app._busy)
    original=backup.read_bytes()
    app.actual_level_vars['red'].set('1')
    app.transfer_anchor_levels['orange'].set('2')
    monkeypatch.setattr('session_ui.filedialog.askopenfilename',lambda **kw:str(backup))
    assert app._import_session()
    pump(app,lambda:not app._busy)
    assert app.actual_level_vars['red'].get()=='987'
    assert app.transfer_anchor_levels['orange'].get()=='650'
    assert app.transfer_actual_levels['orange'].get()=='123'
    assert app.transfer_measurement_path.get()=='draft.csv'
    assert app.calibration_paths
    assert backup.read_bytes()==original
    assert not app._test_dialogs


def test_automatic_restore_latest_save_skips_empty_and_corrupt(workbench,tmp_path):
    app=workbench
    setup_ui(app,tmp_path)
    app.transfer_anchor_levels['orange'].set('777')
    state=app._session_snapshot()
    folder=tmp_path/'startup'
    old=folder/'20200101_old_instance.json'
    store.save_session(old,state)
    empty=folder/'20990101_empty.json'
    store.save_session(empty,dict(inputs=app._session_initial_inputs,batches=(),records=(),drafts={}))
    corrupt=folder/'20990102_broken.json'
    corrupt.write_text('broken',encoding='utf-8')
    for path,mtime in ((old,100),(empty,200),(corrupt,300)):
        os.utime(path,(mtime,mtime))
    original=old.read_bytes()
    app._session_path=folder/'new_instance.json'
    assert app._restore_session(None,automatic=True)
    pump(app,lambda:not app._busy)
    assert app.transfer_anchor_levels['orange'].get()=='777'
    assert '已自动恢复' in app.status_text.get()
    assert '跳过损坏' in app.status_text.get()
    assert old.read_bytes()==original and corrupt.read_text()=='broken'
    assert imports.session_files(folder)[0] in (app._session_path,corrupt)
    assert not app._test_dialogs


def test_pending_restore_never_overwrites_new_user_edits(workbench,tmp_path,monkeypatch):
    app=workbench
    path=tmp_path/'saved.json'
    store.save_session(path,app._session_snapshot())
    started,release=threading.Event(),threading.Event()
    read=imports.load_record
    def slow(*a,**kw):
        started.set()
        assert release.wait(10)
        return read(*a,**kw)
    monkeypatch.setattr('session_ui.load_record',slow)
    try:
        assert app._restore_session(path)
        pump(app,started.is_set)
        app.actual_level_vars['orange'].set('2222')
    finally:
        release.set()
        pump(app,lambda:not app._busy)
    assert app.actual_level_vars['orange'].get()=='2222'
    assert '丢弃' in app.status_text.get()


def test_session_checksum_not_bypassed_by_import(workbench,tmp_path):
    app=workbench
    path=tmp_path/'bad.json'
    store.save_session(path,app._session_snapshot())
    doc=json.loads(path.read_text(encoding='utf-8'))
    doc['sha256']='0'*64
    path.write_text(json.dumps(doc),encoding='utf-8')
    with pytest.raises(ValueError,match='校验'):
        imports.load_record(path,api,app._session_initial_inputs)


def test_new_window_autoloads_shared_session_without_manual_entry(workbench,tmp_path,monkeypatch):
    import workbench_ui
    app=workbench
    app.actual_level_vars['orange'].set('2048')
    state=app._session_snapshot()
    folder=tmp_path/'next_release'
    backup=folder/'sessions'/'prior.json'
    store.save_session(backup,state)
    original=hashlib.sha256(backup.read_bytes()).hexdigest()
    monkeypatch.setattr(workbench_ui,'preference_path',lambda:folder/'preferences.json')
    root=api.tk.Tk()
    root.withdraw()
    try:
        new=api.FiveColorReconstructionApp(root)
        # Process scheduled startup recovery and background delivery.
        pump(new,lambda:new.actual_level_vars['orange'].get()=='2048' and not new._busy)
        assert new.target_path.get()==state['inputs']['target_path']
        assert new.combined_path.get()==state['inputs']['combined_path']
        assert new.transfer_window is None  # Input-only restoration opens no secondary window.
        assert new._session_path!=backup
    finally:
        root.destroy()
    assert hashlib.sha256(backup.read_bytes()).hexdigest()==original


def test_empty_launch_creates_no_session(workbench,tmp_path,monkeypatch):
    import workbench_ui
    folder=tmp_path/'blank_launch'
    monkeypatch.setattr(workbench_ui,'preference_path',lambda:folder/'preferences.json')
    root=api.tk.Tk()
    root.withdraw()
    try:
        app=api.FiveColorReconstructionApp(root)
        assert not imports.has_work(app._session_snapshot())
        app._save_session_now()
        assert not app._session_writing and not app._session_path.exists()
    finally:
        root.destroy()
