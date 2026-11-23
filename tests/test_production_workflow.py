"""Production identity, operator confirmation, templates and fast portable restore."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import json

import numpy as np
import pytest

import five_color_reconstruction_tool as api
import group_transfer as gt
import session_store as store
import session_import as imports
import production_workflow as production
from group_measurement_report import build_group_report, export_group_measurement_report
from test_group_transfer import setup_ui, ANCHOR, setup_curves, make_batch
from test_workbench_ui import workbench
from test_performance_workflow import pump


@pytest.mark.parametrize('text, expected', [
    ('A\t173\nR\t105\nG\t153\nB\t18\nUV\t8', (173,105,153,18,8)),
    ('105 173 153 18 8', (173,105,153,18,8)),
    ('A 173 / R 105 / G 153 / B 18 / UV 8', (173,105,153,18,8)),
    ('b=18, R=105, uv=8, A=173, G=153', (173,105,153,18,8)),
    ('紫光:0\n蓝光:4095\n绿光:123\n红光:100\n橙光:2500', (2500,100,123,4095,0)),
])
def test_paste_labels_and_explicit_order(text, expected):
    assert production.parse_level_paste(text) == expected


@pytest.mark.parametrize('text', ['', '173 105 153 18', '1 2 3 4 4096',
    'A:1 A:2 R:3 G:4 UV:5', 'A:1 R:2 G:3 B:4 UV:5 note', '1 2 3 4 -1', '1.5 2 3 4 5'])
def test_bad_paste_rejected_atomically(text):
    with pytest.raises(ValueError):
        production.parse_level_paste(text)


def test_final_binding_requires_device_latest_saved_comparable_records(tmp_path):
    batch = make_batch(setup_curves(tmp_path), mode=gt.MATLAB_MODE)
    records = tuple(gt.record_measurement(api, batch, n, batch.anchor_measured, ANCHOR)
                    for n in range(1,12) if n != 3)
    grouped = production.group_records(batch, records)
    job = dict(device='SN-001')
    with pytest.raises(ValueError, match='编号'):
        production.confirm_group(batch, 3, grouped, {})
    for n in range(1,12):
        job = production.confirm_group(batch, n, grouped, job)
    assert production.final_selection(batch, records, job) == records
    assert production.group_status(batch, 3, grouped, job) == '已确认'
    newer = replace(records[-1], actual_levels=(4095,800,1200,400,90), created_at='2020-01-01')
    grouped = production.group_records(batch, (*records,newer))
    assert production.group_status(batch, 11, grouped, job) == '待复核'
    with pytest.raises(ValueError, match='11'):
        production.final_selection(batch, (*records,newer), job)
    job['pending'] = ['3']
    with pytest.raises(ValueError, match='输入已修改'):
        production.confirm_group(batch, 3, grouped, job)


def test_signature_matches_legacy_vectors_and_preserves_repeat_counts(tmp_path):
    batch = make_batch(setup_curves(tmp_path))
    record = gt.record_measurement(api,batch,3,batch.anchor_measured,ANCHOR)
    legacy = replace(record, measured=replace(record.measured,
        wavelengths=tuple(record.measured.wavelengths.tolist()),
        intensities=tuple(record.measured.intensities.tolist())))
    assert store.record_signature(record) == store.record_signature(legacy)
    assert store.additional_records((record,), (legacy,legacy)) == (legacy,)


def test_device_paste_save_next_confirm_pending_and_snapshot(workbench,tmp_path,monkeypatch):
    app = workbench
    path = setup_ui(app,tmp_path)
    app._apply_production_job(dict(device='SN-001',product='产品A'))
    assert app.transfer_measurement_panel.winfo_manager()
    assert app._confirm_production_group()  # stored anchor, actuals are never fabricated
    assert all(v.get() == '' for v in app.transfer_actual_levels.values())
    assert app.transfer_tree.set('3','status') == '已确认'
    app.transfer_tree.selection_set('1')
    app._select_transfer_group()
    monkeypatch.setattr(app.root,'clipboard_get',lambda:'320 650 510 140 33')
    assert app._paste_production_levels()
    app.transfer_measurement_path.set(str(path))
    assert app._record_transfer_measurement(advance=True)
    pump(app,lambda:not app._busy)
    assert app._transfer_selected == 2
    assert len(app.transfer_records) == 1
    assert app.transfer_records[0].actual_levels == ANCHOR
    assert all(not v.get() for v in app.transfer_actual_levels.values())
    app.transfer_tree.selection_set('1')
    app._select_transfer_group()
    assert app._confirm_production_group()
    assert app.transfer_tree.set('1','status') == '已确认'
    app.transfer_actual_levels['orange'].set('651')
    assert app.transfer_tree.set('1','status') == '待复核'
    assert not app._confirm_production_group()
    before = app._measurement_draft()
    monkeypatch.setattr(app.root,'clipboard_get',lambda:'1 2 3')
    assert not app._paste_production_levels()
    assert app._measurement_draft() == before
    backup = tmp_path/'production.json'
    store.save_session(backup,app._session_snapshot())
    loaded = store.load_session(backup,api)
    assert loaded['production']['positions'][app.transfer_batch.identity] == 1
    assert loaded['production']['jobs'][app.transfer_batch.identity]['device'] == 'SN-001'
    assert not app._test_dialogs


def test_next_device_template_clears_dut_and_survives_restore(workbench,tmp_path):
    app=workbench
    setup_ui(app,tmp_path)
    batch=app.transfer_batch
    app._save_production_template('产品A')
    app._apply_production_job(dict(device='SN-001',template='产品A'))
    assert app._confirm_production_group()
    with pytest.raises(ValueError,match='编号不能更换'):
        app._apply_production_job(dict(device='SN-999'))
    app._apply_production_job(dict(device='SN-002',template='产品A'),new_device=True)
    assert app.transfer_batch is None and not app.calibration and not app.calibration_paths
    assert not app.transfer_anchor_path.get() and not app.transfer_measurement_path.get()
    assert all(not v.get() for v in app.transfer_anchor_levels.values())
    assert all(not v.get() for v in app.transfer_actual_levels.values())
    assert app.transfer_batches == [batch]
    assert app.production['jobs'][batch.identity]['finals']['3']['record'] == 'anchor'
    np.testing.assert_array_equal(app._template_standard().intensities,batch.standard.intensities)
    assert app._template_standard().input_file is None
    backup=tmp_path/'next-device.json'
    store.save_session(backup,app._session_snapshot())
    assert app._restore_session(backup)
    pump(app,lambda:not app._busy)
    assert app.transfer_batch is None and app.production['draft']['device']=='SN-002'
    assert app._template_standard() is not None
    assert not app._test_dialogs


def test_import_reads_once_coalesces_invalidation_and_resumes_group(workbench,tmp_path,monkeypatch):
    app=workbench
    setup_ui(app,tmp_path)
    app._apply_production_job(dict(device='SN-001'))
    app.transfer_tree.selection_set('8')
    app._select_transfer_group()
    backup=tmp_path/'import.json'
    store.save_session(backup,app._session_snapshot())
    opened=[]
    original_open=Path.open
    def observe(path,*args,**kwargs):
        if path==backup:
            opened.append(path)
        return original_open(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',observe)
    parsed=imports.load_record(backup,api,app._session_initial_inputs)
    assert len(opened)==1
    invalidations=[]
    invalidate=app._invalidate_all
    def track(*args,**kwargs):
        if not app._suspend_invalidation:
            invalidations.append(True)
        return invalidate(*args,**kwargs)
    monkeypatch.setattr(app,'_invalidate_all',track)
    assert app._restore_session(backup)
    pump(app,lambda:not app._busy)
    assert len(invalidations)==1
    assert app._transfer_selected==8 and app._transfer_historical
    assert app.production['jobs'][app.transfer_batch.identity]['device']=='SN-001'
    assert app.production==parsed['production']


def test_final_pdf_archive_identity_confirmation_and_restore(tmp_path):
    batch=make_batch(setup_curves(tmp_path),mode=gt.MATLAB_MODE)
    records=tuple(gt.record_measurement(api,batch,n,batch.anchor_measured,ANCHOR)
                  for n in range(1,12) if n!=3)
    grouped=production.group_records(batch,records)
    job=dict(device='SN-001',product='产品A',operator='验收')
    with pytest.raises(ValueError,match='尚未确认'):
        build_group_report(api,batch,records,job=job,final_only=True)
    for n in range(1,12):
        job=production.confirm_group(batch,n,grouped,job)
    metadata=production.empty_production()
    metadata['jobs'][batch.identity]=job
    metadata['selected']=batch.identity
    state=dict(inputs={},batches=(batch,),records=records,drafts={},production=metadata)
    output=export_group_measurement_report(tmp_path/'out',api,batch,records,
                                          job=job,final_only=True,session=state)
    assert (output/'十一组实测对比报告.pdf').read_bytes().startswith(b'%PDF-')
    assert 'SN-001' in (output/'十一组实测档位.csv').read_text(encoding='utf-8-sig')
    assert store.load_session(output/'记录备份.json',api)['production']==metadata
    exported=gt.export_transfer_session(tmp_path/'archives',(batch,),records,production=metadata)
    restored=imports.load_record(exported/'完整记录.json',api,{})
    assert restored['production']==metadata
    production.final_selection(restored['batches'][0],restored['records'],restored['production']['jobs'][batch.identity])


def test_invalid_production_document_rejected(tmp_path):
    batch=make_batch(setup_curves(tmp_path))
    state=production.empty_production()
    for key,value in [('selected', []),('draft',{'device':'a'}),('jobs',{'missing':{}})]:
        broken=deepcopy(state)
        broken[key]=value
        with pytest.raises(ValueError):
            production.validate_production(broken,{batch.identity},api)


def test_initial_device_identity_keeps_prepared_calibration(workbench,tmp_path):
    from test_group_transfer import start_calibration
    app=workbench
    start_calibration(app,tmp_path)
    app._show_group_transfer()
    curves=app.calibration
    paths=dict(app.calibration_paths)
    app.transfer_anchor_levels['orange'].set('725')
    app._apply_production_job(dict(device='FIRST-DEVICE'))
    assert app.calibration is curves and app.calibration_paths==paths
    assert app.transfer_anchor_levels['orange'].get()=='725'
    assert app.production['draft']['device']=='FIRST-DEVICE'
    with pytest.raises(ValueError,match='下一台'):
        app._apply_production_job(dict(device='ANOTHER-DEVICE'))


def test_template_name_collision_does_not_change_imported_standard(workbench,tmp_path):
    app=workbench
    setup_ui(app,tmp_path)
    app._save_production_template('产品A')
    app._apply_production_job(dict(device='SN-001',template='产品A'))
    app._apply_production_job(dict(device='SN-002',template='产品A'),new_device=True)
    backup=tmp_path/'incoming.json'
    imported_standard=app._template_standard()
    store.save_session(backup,app._session_snapshot())
    local=app.production['templates']['产品A']
    app.production['templates']['产品A']={**local,'standard':replace(
        local['standard'],intensities=local['standard'].intensities*2)}
    assert app._restore_session(backup)
    pump(app,lambda:not app._busy)
    assert len(app.production['templates'])==2
    assert app.production['draft']['template']=='产品A (导入2)'
    np.testing.assert_array_equal(app._template_standard().intensities,imported_standard.intensities)
