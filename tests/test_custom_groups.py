"""End additions preserve stable measured identity through numbering, export and recovery."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import csv
import json
import math
import threading

import numpy as np
import pytest
from matplotlib import rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg

import five_color_reconstruction_tool as api
import group_transfer as gt
import group_optimization as opt
import group_measurement_report as reports
import custom_groups as groups
import production_workflow as production
import session_import as imports
import session_store as store
from test_group_transfer import setup_curves, make_batch, setup_ui, ANCHOR
from test_group_optimization import batch_case
from test_workbench_ui import workbench
from test_performance_workflow import pump


def test_prepend_append_and_prepend_again_preserve_actual_identity(tmp_path):
    original = make_batch(setup_curves(tmp_path), mode=gt.MATLAB_MODE)
    record = gt.record_measurement(api, original, 1, original.anchor_measured, ANCHOR)
    signature = store.record_signature(record)
    first = groups.extend_batch(api,original,'before',(None,None))
    extended = groups.extend_batch(api,first,'after',(None,))
    extended = groups.extend_batch(api,extended,'before',(None,))
    assert groups.group_ids(extended) == (15,12,13,*range(1,12),14)
    assert groups.display_number(extended,1)==4
    assert groups.display_number(extended,3)==6
    assert groups.get_group(extended,3) is original.groups[2]
    assert extended.anchor_measured is original.anchor_measured and extended.identity==original.identity
    assert store.record_signature(record)==signature
    selected=reports.select_measurements(api,extended,(record,))
    assert selected[3].actual==ANCHOR and selected[5].source_kind.startswith('基准')
    assert selected[0].actual==() and selected[-1].actual==()
    assert len(selected)==15
    for number in (12,13,14,15):
        saved=gt.record_measurement(api,extended,number,original.anchor_measured,ANCHOR)
        assert saved.comparison.mode==gt.MATLAB_MODE and saved.comparison.overlap==pytest.approx(100)


def test_custom_fixed_orange_prediction_matches_existing_solver_and_bounds(tmp_path):
    batch=batch_case(tmp_path,method=opt.FIXED_A)
    updated=groups.extend_batch(api,batch,'after',(1000,4095))
    original=groups.get_group(batch,4)
    new=groups.get_group(updated,12)
    assert new.channels[0].suggested==1000 and new.optimization.fixed_orange==1000
    assert tuple(c.suggested for c in new.channels)==tuple(c.suggested for c in original.channels)
    assert groups.get_group(updated,13).channels[0].suggested==4095
    for added in updated.groups[-2:]:
        assert all(c.reference is None and c.ratio is None for c in added.channels)
        assert all(0<=c.suggested<=4095 for c in added.channels)
        assert added.shape_comparison.mode==gt.MATLAB_MODE
    with pytest.raises(ValueError,match='0–4095'):
        groups.extend_batch(api,batch,'after',(4096,))
    with pytest.raises(ValueError,match='标定范围'):
        groups.extend_batch(api,batch,'before',(1,))
    assert len(batch.groups)==11
    measured=gt.record_measurement(api,updated,12,batch.anchor_measured,ANCHOR)
    result=opt.refine_measurement(api,updated,12,measured.measured,measured.actual_levels)
    assert result.suggested_levels[0]==ANCHOR[0]
    state=dict(inputs={},batches=(updated,),records=(measured,),drafts={})
    store.save_session(tmp_path/'fixed.json',state)
    restored=store.load_session(tmp_path/'fixed.json',api)
    assert groups.group_ids(restored['batches'][0])==groups.group_ids(updated)


@pytest.mark.parametrize('text,predict', [
    ('',True),('4096',True),('-1',True),('1.5',True),('nan',True),
    ('0',False),('-1',False),('118',False),('1.5',False)])
def test_invalid_additions(text,predict):
    with pytest.raises(ValueError):
        groups.parse_additions(text,predict=predict,existing_count=11)


def test_batch_additions_respect_count_and_order():
    assert groups.parse_additions('0，100 4095',predict=True,existing_count=11)==(0,100,4095)
    assert groups.parse_additions('3',predict=False,existing_count=11)==(None,)*3


def test_independent_identical_blank_additions_do_not_mix_devices_records(tmp_path):
    batch=make_batch(setup_curves(tmp_path))
    one=groups.extend_batch(api,batch,'before',(None,))
    two=groups.extend_batch(api,batch,'before',(None,))
    assert one.groups[0].number==two.groups[0].number
    with pytest.raises(ValueError,match='冲突'):
        groups.merge_groups(one,two)


def test_legacy_batch_custom_group_uses_matlab_alignment_for_tuning(tmp_path):
    batch=make_batch(setup_curves(tmp_path))
    assert batch.anchor_comparison.alignment_sample is None
    added=groups.extend_batch(api,batch,'after',(1000,))
    record=gt.record_measurement(api,added,12,batch.anchor_measured,ANCHOR)
    result=opt.refine_measurement(api,added,12,record.measured,record.actual_levels)
    assert result.before.alignment_sample==299 and result.after.alignment_sample==299
    assert result.suggested_levels[0]==ANCHOR[0]
    state=dict(inputs={},batches=(added,),records=(record,),drafts={})
    store.save_session(tmp_path/'legacy_custom.json',state)
    restored=store.load_session(tmp_path/'legacy_custom.json',api)
    assert restored['batches'][0].mode==batch.mode
    assert groups.comparison_mode(restored['batches'][0],12)==gt.MATLAB_MODE
    output=gt.export_transfer_session(tmp_path/'archive',(added,),(record,))
    with (output/'批次01/12组建议汇总.csv').open(encoding='utf-8-sig') as f:
        rows=list(csv.DictReader(f))
    assert rows[-1]['匹配口径']==gt.MATLAB_MODE
    assert rows[-1]['预测方法']==opt.FIXED_A


def test_roundtrip_report_csv_matlab_order_and_pagination(tmp_path):
    batch=make_batch(setup_curves(tmp_path),mode=gt.MATLAB_MODE)
    batch=groups.extend_batch(api,batch,'before',(None,None))
    batch=groups.extend_batch(api,batch,'after',(None,None))
    records=tuple(gt.record_measurement(api,batch,n,batch.anchor_measured,(n,2*n,3*n,4*n,5*n))
                  for n in groups.group_ids(batch))
    grouped=production.group_records(batch,records)
    job=dict(device='CUSTOM-GROUPS')
    for number in groups.group_ids(batch):
        job=production.confirm_group(batch,number,grouped,job)
    metadata=production.empty_production()
    metadata['jobs'][batch.identity]=job
    metadata['positions'][batch.identity]=15
    metadata['selected']=batch.identity
    state=dict(inputs={},batches=(batch,),records=records,drafts={},production=metadata)
    store.save_session(tmp_path/'record.json',state)
    assert len(store.load_session(tmp_path/'record.json',api)['batches'][0].groups)==15
    output=gt.export_transfer_session(tmp_path/'archive',(batch,),records,production=metadata)
    restored=imports.load_record(output/'完整记录.json',api,{})
    recovered=restored['batches'][0]
    assert groups.group_ids(recovered)==groups.group_ids(batch)
    assert production.final_selection(recovered,restored['records'],
                                     restored['production']['jobs'][batch.identity])
    with (output/'批次01/逐组实测记录.csv').open(encoding='utf-8-sig') as f:
        rows=list(csv.DictReader(f))
    assert [int(r['组']) for r in rows]==list(range(1,16))
    assert [int(r['A实际']) for r in rows]==list(groups.group_ids(batch))
    matlab=(output/'批次01/15组建议数组.m').read_text(encoding='utf-8')
    assert '显示组1至15' in matlab and '第5组为原第3组基准' in matlab
    with rc_context(reports.STYLE):
        report=reports.build_group_report(api,batch,records,job=job,final_only=True)
        assert len(report.pages)==math.ceil(15/11)+math.ceil(15/2)
        assert len(report.pages[0].axes)==len(report.pages[1].axes)==0
        assert sum(len(f.axes) for f in report.pages)==15
        for figure in report.pages[:2]:
            canvas=FigureCanvasAgg(figure)
            canvas.draw()
            for text in figure.texts:
                box=text.get_window_extent(canvas.get_renderer())
                assert box.x0>=0 and box.y0>=0 and box.x1<=figure.bbox.width and box.y1<=figure.bbox.height
    # The published report uses display numbers, while its backup keeps stable IDs.
    exported=reports.export_group_measurement_report(tmp_path/'report',api,batch,records,
                                                     job=job,final_only=True,session=state)
    assert (exported/'15组实测对比报告.pdf').is_file()
    with (exported/'15组实测档位.csv').open(encoding='utf-8-sig') as f:
        rows=list(csv.DictReader(f))
    assert rows[0]['组']=='1' and rows[0]['A实际']=='12'
    assert rows[4]['组']=='5' and rows[4]['A实际']=='3'


def test_ui_add_save_next_and_old_backup_do_not_lose_extension(workbench,tmp_path,monkeypatch):
    app=workbench
    path=setup_ui(app,tmp_path)
    app._apply_production_job(dict(device='GROUP-001'))
    original=app.transfer_batch
    assert app._confirm_production_group()
    app.transfer_tree.selection_set('1')
    app._select_transfer_group()
    app.transfer_actual_levels['orange'].set('173')
    old=tmp_path/'old.json'
    store.save_session(old,app._session_snapshot())
    assert app._add_transfer_groups('before',(None,None))
    pump(app,lambda:not app._busy)
    batch=app.transfer_batch
    assert app._transfer_selected==12 and len(batch.groups)==13
    assert app._production_template_layout==groups.layout_for(batch)
    assert app.transfer_generate_button.cget('text')=='生成13组 →'
    assert app.transfer_tree.set('3','name')=='5'
    assert app.transfer_tree.set('3','status')=='已确认'
    assert app._transfer_drafts[1][2][0]=='173'
    assert not any(v.get() for v in app.transfer_actual_levels.values())
    app.transfer_measurement_path.set(str(path))
    for variable,value in zip(app.transfer_actual_levels.values(),ANCHOR):
        variable.set(str(value))
    assert app._record_transfer_measurement(advance=True)
    pump(app,lambda:not app._busy)
    assert app._transfer_selected==13
    record=app.transfer_records[-1]
    assert record.group_number==12
    app.transfer_tree.selection_set('12')
    app._select_transfer_group()
    assert app._confirm_production_group()
    assert '第1组已确认'==app.transfer_status.get()
    assert app.production_final_report_button.instate(['disabled'])
    assert app._restore_session(old)
    pump(app,lambda:not app._busy)
    assert len(app.transfer_batch.groups)==13 and len(app.transfer_records)==1
    assert app.transfer_records[0] is record
    assert app.transfer_tree.set('3','status')=='已确认'
    assert app._transfer_historical
    assert not app._add_transfer_groups('after',(None,))
    monkeypatch.setattr('group_transfer_ui.messagebox.askyesno',lambda *a,**kw:True)
    assert app._continue_transfer()
    pump(app,lambda:not app._busy)
    assert app._add_transfer_groups('after',(None,))
    pump(app,lambda:not app._busy)
    assert len(app.transfer_batch.groups)==14
    assert not app._test_dialogs


def test_import_newer_extension_and_conflict_is_atomic(workbench,tmp_path):
    app=workbench
    setup_ui(app,tmp_path)
    original=app.transfer_batch
    later=groups.extend_batch(api,original,'before',(None,))
    state=app._session_snapshot()
    state['batches']=(later,)
    newer=tmp_path/'newer.json'
    store.save_session(newer,state)
    assert app._restore_session(newer)
    pump(app,lambda:not app._busy)
    assert groups.group_ids(app.transfer_batch)==groups.group_ids(later)
    conflicting=replace(later,groups=(replace(later.groups[0],model_note='different task'),*later.groups[1:]))
    state['batches']=(conflicting,)
    store.save_session(tmp_path/'conflict.json',state)
    before=app._session_snapshot()
    assert app._restore_session(tmp_path/'conflict.json')
    pump(app,lambda:not app._busy)
    assert app.transfer_batch is before['batches'][0]
    assert '冲突' in app.status_text.get() or app._test_dialogs


def test_template_reuses_extended_layout_without_actuals(workbench,tmp_path):
    app=workbench
    setup_ui(app,tmp_path)
    assert app._add_transfer_groups('before',(None,))
    pump(app,lambda:not app._busy)
    assert app._add_transfer_groups('after',(None,None))
    pump(app,lambda:not app._busy)
    batch=app.transfer_batch
    app._save_production_template('CUSTOM-LAYOUT')
    template=app.production['templates']['CUSTOM-LAYOUT']
    assert template['layout']==groups.layout_for(batch)
    app._apply_production_job(dict(device='NEW-DEVICE',template='CUSTOM-LAYOUT'),new_device=True)
    assert app._production_template_layout==template['layout']
    assert not app.calibration and not app.transfer_anchor_path.get()
    base=make_batch(dict(batch.curves),mode=gt.MATLAB_MODE)
    generated=groups.apply_layout(api,base,template['layout'])
    assert len(generated.groups)==14 and groups.display_number(generated,3)==4
    assert all(g.predicted is None for g in generated.groups if g.number>11)


def test_add_in_background_rejects_changed_baseline(workbench,tmp_path,monkeypatch):
    app=workbench
    setup_ui(app,tmp_path)
    entered,release=threading.Event(),threading.Event()
    original=groups.extend_batch
    def slow(*args,**kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args,**kwargs)
    monkeypatch.setattr('custom_groups_ui.extend_batch',slow)
    try:
        assert app._add_transfer_groups('after',(None,))
        pump(app,entered.is_set)
        app.transfer_anchor_levels['orange'].set('651')
    finally:
        release.set()
        pump(app,lambda:not app._busy)
    assert app.transfer_batch is None and len(app.transfer_batches[-1].groups)==11
    assert '丢弃' in app.status_text.get()
