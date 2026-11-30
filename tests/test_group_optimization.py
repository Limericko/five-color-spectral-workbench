"""Model limits, integer outputs, no false measurements, and v1/v2 compatibility."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import threading

import numpy as np
import pytest

import five_color_reconstruction_tool as api
import group_optimization as opt
import group_transfer as gt
import session_store as store
from test_group_transfer import setup_curves,setup_ui,ANCHOR
from test_workbench_ui import workbench
from test_performance_workflow import pump


def case(tmp_path):
    curves=setup_curves(tmp_path)
    measured=gt.model_spectrum(api,curves,ANCHOR)
    return curves,measured


def batch_case(tmp_path,**kwargs):
    curves,measured=case(tmp_path)
    return opt.predict_optimized(api,curves,measured,measured,ANCHOR,confirmed=True,**kwargs)


@pytest.mark.parametrize('value',['1,2','0.5,0.75,2,3,4,5,6,7,8,9,10',
    '0.5,0.75,1,1,1,1,1,1,1,1,1','nan,0.75,1,2,3,4,5,6,7,8,9',
    '-1,0.75,1,2,3,4,5,6,7,8,9'])
def test_invalid_targets_rejected(value):
    with pytest.raises(ValueError):
        opt.parse_targets(value)


def test_known_full_spectrum_ladder_with_measured_limits(tmp_path):
    batch=batch_case(tmp_path)
    assert batch.optimization.method==opt.OPTIMIZED
    assert batch.optimization.fit_error_percent<1e-8
    assert batch.anchor_levels==ANCHOR
    assert tuple(c.suggested for c in batch.groups[2].channels)==ANCHOR
    available=[g for g in batch.groups if g.complete]
    outputs=[g.optimization.predicted_output for g in available]
    assert all(a<b for a,b in zip(outputs,outputs[1:]))
    for group in batch.groups:
        fit=group.optimization
        if group.complete and group.number!=3:
            assert abs(fit.predicted_output/fit.target_output-1)<=.02
            assert group.shape_comparison.overlap>=90
        for c in group.channels:
            curve=dict(batch.curves)[c.key]
            assert min(curve.column_levels)<=c.suggested<=max(curve.column_levels)
    assert batch.anchor_measured.name==batch.standard.name


def test_impossible_high_output_flagged_not_silently_scaled(tmp_path):
    batch=batch_case(tmp_path,targets='0.5,.75,1,3,5,10,20,30,40,50,60')
    last=batch.groups[-1]
    assert not last.complete and last.optimization.target_output==60
    assert '未达' in last.model_note
    path=gt.export_transfer_session(tmp_path/'exports',(batch,),())
    array=(path/'批次01/十一组建议数组.m').read_text(encoding='utf-8')
    assert 'NaN' in array
    doc=json.loads((path/'完整记录.json').read_text(encoding='utf-8'))
    assert doc['batches'][0]['optimization']['targets'][-1]==60
    assert not doc['batches'][0]['groups'][-1]['optimization']['acceptable']


def test_default_low_guard_and_explicit_low_estimate(tmp_path):
    curves,measured=case(tmp_path)
    targets='.1,.2,1,1.1,1.2,1.3,1.4,1.5,1.6,1.7,1.8'
    blocked=opt.predict_optimized(api,curves,measured,measured,ANCHOR,
                                 confirmed=True,targets=targets)
    allowed=opt.predict_optimized(api,curves,measured,measured,ANCHOR,
                                 confirmed=True,targets=targets,allow_low=True)
    assert not blocked.groups[0].complete
    # Explicit estimation extends the domain, but does not waive the shape gate.
    assert abs(allowed.groups[0].optimization.predicted_output/.1-1)<=.02
    assert allowed.groups[0].complete == (allowed.groups[0].shape_comparison.overlap>=90)
    assert any('低于最低' in c.note for c in allowed.groups[0].channels)


def test_model_unit_and_fit_error_guards(tmp_path):
    curves,measured=case(tmp_path)
    with pytest.raises(ValueError,match='单位'):
        opt.predict_optimized(api,curves,measured,replace(measured,unit='unknown'),ANCHOR,confirmed=True)
    flat=replace(measured,intensities=np.ones_like(measured.intensities))
    with pytest.raises(ValueError,match='解释混光'):
        opt.predict_optimized(api,curves,measured,flat,ANCHOR,confirmed=True)
    with pytest.raises(ValueError,match='已测范围'):
        opt.predict_optimized(api,curves,measured,measured,(1,*ANCHOR[1:]),confirmed=True,allow_low=True)


def test_local_feedback_preserves_actual_and_never_regresses(tmp_path):
    curves,measured=case(tmp_path)
    changed=tuple(round(v*factor) for v,factor in zip(ANCHOR,(1.02,1.08,.94,1.05,1.01)))
    standard=gt.model_spectrum(api,curves,changed)
    batch=opt.predict_optimized(api,curves,standard,measured,ANCHOR,confirmed=True)
    result=opt.refine_measurement(api,batch,3,measured,ANCHOR)
    assert batch.anchor_levels==ANCHOR and not batch.refinements
    assert result.actual_levels==ANCHOR and result.improved
    assert result.after.overlap>=result.before.overlap
    assert abs(result.output_change_percent)<=3
    assert np.all(result.predicted.intensities>=0)
    assert result.after.relative_rmse <= result.before.relative_rmse+1e-8
    for old,new,(_,curve) in zip(ANCHOR,result.suggested_levels,batch.curves):
        assert abs(new-old)<=old*.2+1e-9
        assert min(curve.column_levels)<=new<=max(curve.column_levels)


def test_perfect_measurement_is_kept_and_schema2_export_roundtrip(tmp_path):
    batch=batch_case(tmp_path)
    result=opt.refine_measurement(api,batch,3,batch.anchor_measured,ANCHOR)
    assert not result.improved and result.suggested_levels==ANCHOR
    batch=replace(batch,refinements=(result,))
    path=tmp_path/'session.json'
    state=dict(inputs={},batches=(batch,),records=(),drafts={})
    store.save_session(path,state)
    recovered=store.load_session(path,api)['batches'][0]
    assert recovered.optimization.targets==batch.optimization.targets
    assert recovered.refinements[0].suggested_levels==ANCHOR
    output=gt.export_transfer_session(tmp_path/'export',(batch,),())
    doc=json.loads((output/'完整记录.json').read_text(encoding='utf-8'))
    assert not doc['batches'][0]['refinements'][0]['improved']
    assert (output/'批次01/小步调优建议_未实测.csv').is_file()


def test_legacy_schema_migration_keeps_original_method(tmp_path):
    curves,measured=case(tmp_path)
    batch=gt.predict_groups(api,curves,measured,measured,ANCHOR,mode=gt.MATLAB_MODE,confirmed=True)
    state=dict(inputs={'transfer_mode':gt.MATLAB_MODE},batches=(batch,),records=(),drafts={})
    payload=store.encode(state)
    def old_shape(value):
        if isinstance(value,dict):
            if value.get('type')=='TransferBatch':
                value['fields'].pop('anchor_group')
                value['fields'].pop('optimization')
                value['fields'].pop('refinements')
            if value.get('type')=='TransferGroup':
                value['fields'].pop('optimization')
            for v in value.values():old_shape(v)
        elif isinstance(value,list):
            for v in value:old_shape(v)
    old_shape(payload)
    path=tmp_path/'v1.json'
    doc=dict(schema=1,payload=payload,sha256=hashlib.sha256(store._json(payload).encode('utf-8')).hexdigest())
    path.write_text(json.dumps(doc),encoding='utf-8')
    state=store.load_session(path,api)
    assert state['inputs']['transfer_method']==opt.LEGACY
    assert state['batches'][0].optimization is None and state['batches'][0].refinements==()


def test_ui_default_new_method_refinement_does_not_fill_actual(workbench,tmp_path):
    app=workbench
    assert app.transfer_method.get()==opt.FIXED_A
    setup_ui(app,tmp_path)
    app.transfer_method.set(opt.FIXED_A)
    assert not app.transfer_output_panel.winfo_manager()
    app.transfer_output_targets.set('固定橙光不使用此输入')
    app.transfer_confirm.set(True)
    assert app._generate_transfer()
    pump(app,lambda:not app._busy)
    assert app.transfer_batch.optimization is not None
    assert app.transfer_batch.optimization.method==opt.FIXED_A
    original=app.transfer_batch.anchor_levels
    assert app._refine_transfer()
    pump(app,lambda:not app._busy)
    assert app.transfer_batch.refinements
    assert app.transfer_batch.anchor_levels==original
    assert all(not v.get() for v in app.transfer_actual_levels.values())
    assert app._refinement_window.winfo_exists()
    assert app.transfer_batch.refinements[-1].suggested_levels[0]==original[0]
    app.transfer_method.set(opt.OPTIMIZED)
    assert app.transfer_output_panel.winfo_manager()=='pack'
    app.transfer_method.set(opt.LEGACY)
    assert not app.transfer_output_panel.winfo_manager()


def test_fixed_orange_all_eleven_including_4095_no_area_target(tmp_path):
    batch=batch_case(tmp_path,method=opt.FIXED_A,targets='not an area target')
    assert batch.optimization.method==opt.FIXED_A
    assert batch.optimization.targets==()
    assert batch.optimization.fixed_orange==opt.orange_ladder(ANCHOR)
    assert tuple(c.suggested for c in batch.groups[2].channels)==ANCHOR
    for group,orange in zip(batch.groups,batch.optimization.fixed_orange):
        assert group.channels[0].suggested==orange
        assert group.optimization.fixed_orange==orange
        assert group.optimization.target_output is None
        assert group.predicted is not None
        for c in group.channels:
            curve=dict(batch.curves)[c.key]
            assert min(curve.column_levels)<=c.suggested<=max(curve.column_levels)
    last=batch.groups[-1]
    assert last.channels[0].suggested==4095
    assert not last.complete
    assert '固定橙光未降低' in last.model_note
    output=gt.export_transfer_session(tmp_path/'exports',(batch,),())
    import csv
    with (output/'批次01/十一组建议汇总.csv').open(encoding='utf-8-sig') as f:
        rows=list(csv.DictReader(f))
    assert rows[-1]['固定橙光PWM']=='4095'
    assert rows[-1]['相对输出目标']==''
    assert rows[-1]['建议可用']=='False'
    assert 'NaN' in (output/'批次01/十一组建议数组.m').read_text(encoding='utf-8')
    path=tmp_path/'fixed.json'
    store.save_session(path,dict(inputs={},batches=(batch,),records=(),drafts={}))
    recovered=store.load_session(path,api)['batches'][0]
    assert recovered.optimization.fixed_orange==batch.optimization.fixed_orange
    assert recovered.groups[-1].optimization.target_output is None
    broken=replace(batch,groups=(*batch.groups[:-1],replace(last,
        optimization=replace(last.optimization,fixed_orange=2125))))
    with pytest.raises(ValueError,match='固定橙光'):
        store.validate_state(dict(inputs={},batches=(broken,),records=(),drafts={}),api)


def test_fixed_orange_outside_measured_range_rejected_without_clipping(tmp_path):
    curves,measured=case(tmp_path)
    curve=curves['orange']
    retained=[i for i,p in enumerate(curve.column_levels) if p<=3500]
    curves['orange']=replace(curve,column_levels=tuple(curve.column_levels[i] for i in retained),
        spectra=tuple(curve.spectra[i] for i in retained),
        points=tuple(p for p in curve.points if p[0]<=3500))
    with pytest.raises(ValueError,match='第11组固定A4095'):
        opt.predict_optimized(api,curves,measured,measured,ANCHOR,confirmed=True,method=opt.FIXED_A)


def test_fixed_refinement_holds_selected_actual_not_reference_or_batch_a(tmp_path):
    curves,measured=case(tmp_path)
    standard=gt.model_spectrum(api,curves,(700,350,540,155,38))
    batch=opt.predict_optimized(api,curves,standard,measured,ANCHOR,confirmed=True,method=opt.FIXED_A)
    actual=(710,320,510,140,33)
    actual_spectrum=gt.model_spectrum(api,curves,actual)
    result=opt.refine_measurement(api,batch,4,actual_spectrum,actual)
    assert result.actual_levels==actual
    assert result.suggested_levels[0]==710
    assert batch.groups[3].channels[0].suggested==1000
    assert batch.anchor_levels==ANCHOR
    assert result.after.overlap>=result.before.overlap
    assert result.after.relative_rmse<=result.before.relative_rmse+1e-8
    assert '保持本次实测橙光A710' in result.notes[0]


def test_unlock_orange_on_existing_fixed_anchor_improves_peak_height(tmp_path):
    curves, measured = case(tmp_path)
    standard = gt.model_spectrum(api, curves, (830, *ANCHOR[1:]))
    batch = opt.predict_optimized(api, curves, standard, measured, ANCHOR,
                                  confirmed=True, method=opt.FIXED_A)
    from production_service import refinement
    from types import SimpleNamespace
    record = SimpleNamespace(measured=measured, actual_levels=ANCHOR)
    locked = refinement(batch, 3, record, fixed_orange=True)
    retest = (ANCHOR[0] + 5, ANCHOR[1], ANCHOR[2] + 10, *ANCHOR[3:])
    retuned = refinement(batch, 3, SimpleNamespace(measured=gt.model_spectrum(api, curves, retest),
                         actual_levels=retest), fixed_orange=True, fixed_green=True)
    assert retuned.suggested_levels[0:3:2] == retest[0:3:2]
    assert retuned.after.overlap >= retuned.before.overlap
    unlocked = refinement(batch, 3, record, fixed_orange=False)
    assert locked.suggested_levels[0] == ANCHOR[0] < unlocked.suggested_levels[0]
    assert unlocked.after.overlap > max(locked.after.overlap, unlocked.before.overlap)
    assert unlocked.after.relative_rmse <= unlocked.before.relative_rmse
    assert abs(unlocked.output_change_percent) <= 3
    assert batch.anchor_levels == record.actual_levels == ANCHOR
    assert not batch.refinements and batch.optimization.method == opt.FIXED_A


def test_schema2_relative_output_preserved_with_schema3_migration(tmp_path):
    batch=batch_case(tmp_path)
    payload=store.encode(dict(inputs={'transfer_method':opt.OPTIMIZED},
        batches=(batch,),records=(),drafts={}))
    def v2(value):
        if isinstance(value,dict):
            if value.get('type') in ('OptimizationInfo','GroupFit'):
                value['fields'].pop('fixed_orange')
            for v in value.values():v2(v)
        elif isinstance(value,list):
            for v in value:v2(v)
    v2(payload)
    path=tmp_path/'v2.json'
    doc=dict(schema=2,payload=payload,sha256=hashlib.sha256(store._json(payload).encode('utf-8')).hexdigest())
    path.write_text(json.dumps(doc),encoding='utf-8')
    recovered=store.load_session(path,api)
    assert recovered['inputs']['transfer_method']==opt.OPTIMIZED
    old=recovered['batches'][0]
    assert old.optimization.fixed_orange==()
    assert old.optimization.targets==batch.optimization.targets
    assert old.groups[-1].optimization.target_output==2.2
    assert old.groups[-1].optimization.fixed_orange is None


def test_ui_stale_refinement_discarded(workbench,tmp_path,monkeypatch):
    app=workbench
    setup_ui(app,tmp_path)
    run=opt.refine_measurement
    started,release=threading.Event(),threading.Event()
    def delayed(*args,**kw):
        started.set()
        assert release.wait(10)
        return run(*args,**kw)
    monkeypatch.setattr(opt,'refine_measurement',delayed)
    batch=app.transfer_batch
    try:
        assert app._refine_transfer()
        pump(app,started.is_set)
        app.transfer_tree.selection_set('4')
        app._select_transfer_group()
    finally:
        release.set()
        pump(app,lambda:not app._busy)
    assert not batch.refinements
    assert '丢弃' in app.status_text.get()


def test_source_change_rejected(tmp_path):
    batch=batch_case(tmp_path)
    source=Path(batch.snapshots[0].path)
    source.write_bytes(source.read_bytes()+b'\n')
    with pytest.raises(ValueError,match='改变'):
        opt.refine_measurement(api,batch,3,batch.anchor_measured,ANCHOR)


def test_hidden_notebook_resize_finishes_when_mapped(workbench,tmp_path):
    from types import SimpleNamespace
    app=workbench
    app.root.deiconify()
    setup_ui(app,tmp_path)
    app.transfer_notebook.select(app.transfer_anchor_page)
    app.root.update()
    canvas=app.transfer_canvas
    assert not canvas.get_tk_widget().winfo_ismapped()
    canvas.resize(SimpleNamespace(width=520,height=280))
    assert canvas._resizing and canvas._settle_after is None
    app.transfer_notebook.select(app.transfer_review_page)
    pump(app,lambda:canvas.get_tk_widget().winfo_ismapped() and not canvas._resizing)
    canvas.invalidate_layout()
    canvas.draw()
    renderer=canvas.get_renderer()
    for label in (app.transfer_axis.title,app.transfer_axis.xaxis.label,app.transfer_axis.yaxis.label):
        bounds=label.get_window_extent(renderer)
        assert bounds.x0>=-1 and bounds.y0>=-1
        assert bounds.x1<=canvas.figure.bbox.width+1 and bounds.y1<=canvas.figure.bbox.height+1
