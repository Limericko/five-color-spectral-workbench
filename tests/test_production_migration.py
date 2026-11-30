"""Legacy migration contract; numerical fixture helpers only, no GUI tests."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

import custom_groups as groups
import group_optimization as opt
import group_transfer as gt
import production_migration as migration
from production_service import legacy_defaults, template_for
from production_store import ProductionStore
import production_workflow as workflow
import session_import
import session_store as legacy
import spectral_core as api
# Reuse the same synthetic calibration and batch fixtures as the older tests.
# Importing their helpers does not collect or execute their GUI tests/fixtures.
from test_group_transfer import ANCHOR, make_batch, setup_curves


@pytest.fixture(scope='module')
def base(tmp_path_factory):
    return make_batch(setup_curves(tmp_path_factory.mktemp('migration-calibration')),
                      mode=gt.MATLAB_MODE)


@pytest.fixture(scope='module')
def optimized(base):
    return opt.predict_optimized(api, dict(base.curves), base.standard, base.anchor_measured,
                                 base.anchor_levels, confirmed=True)


@pytest.fixture
def store(tmp_path):
    return ProductionStore(tmp_path / 'production.sqlite3')


def measurement(batch, number=1, **changes):
    value = gt.record_measurement(api, batch, number, batch.anchor_measured, ANCHOR,
                                  use_saved_reference=True)
    return replace(value, **changes)


def state_for(batch=None, records=(), **changes):
    return dict(inputs={}, batches=(batch,) if batch else (), records=tuple(records),
                drafts={}, **changes)


def save(tmp_path, state, name='legacy.json'):
    path = tmp_path / name
    legacy.save_session(path, state)
    return path


def snapshot(store):
    with store._connection() as db:
        return '\n'.join(db.iterdump())


def only_task(store):
    rows = store.list_tasks()
    assert len(rows) == 1
    return store.get_task(rows[0]['id'])


def import_state(tmp_path, store, state, name='legacy.json'):
    return migration.import_preview(store, migration.preview_record(save(tmp_path, state, name), store))


def template_state(batch):
    data = workflow.empty_production()
    settings = legacy_defaults()
    settings['transfer_method'] = opt.LEGACY
    settings['transfer_standard_path'] = 'old-standard.csv'
    data['templates']['产品A'] = dict(
        standard=batch.standard, settings={k: settings[k] for k in workflow.TEMPLATE_FIELDS},
        layout=groups.layout_for(batch))
    data['draft'].update(device='NEXT-001', template='产品A')
    return data


def test_preview_is_readonly_and_import_preserves_full_task(tmp_path, store, base):
    batch = groups.extend_batch(api, base, 'before', (None, None), use_saved_reference=True)
    record = measurement(batch, 12, actual_levels=(101, 202, 303, 404, 505))
    production = workflow.empty_production()
    job = dict(device='SN-001', product='产品A', work_order='WO-001', operator='张工')
    job = workflow.confirm_group(batch, 12, workflow.group_records(batch, (record,)), job)
    job = workflow.confirm_group(batch, 3, workflow.group_records(batch, (record,)), job)
    job['pending'] = ['13']
    production['jobs'][batch.identity] = job
    production['positions'][batch.identity] = 13
    production['selected'] = batch.identity
    state = state_for(batch, (record,), production=production)
    state['drafts'] = {batch.identity: {13: ('待测.csv', '2', ('12', '', '3', '', ''))}}
    state['inputs'] = {**legacy_defaults(), 'transfer_anchor_path': '准备输入.csv'}
    path = save(tmp_path, state)
    original, stamp, before = path.read_bytes(), path.stat().st_mtime_ns, snapshot(store)
    preview = migration.preview_record(path, store)
    assert preview['digest'] == hashlib.sha256(original).hexdigest()
    assert not preview['conflicts']
    assert {k: preview['summary'][k] for k in ('tasks', 'groups', 'measurements', 'drafts')} == {
        'tasks': 1, 'groups': 13, 'measurements': 1, 'drafts': 1}
    assert snapshot(store) == before
    assert migration.import_preview(store, preview) == dict(added_tasks=1, added_measurements=1, skipped=0)
    assert path.read_bytes() == original and path.stat().st_mtime_ns == stamp
    task = only_task(store)
    assert task['device'] == 'SN-001' and task['work_order'] == 'WO-001'
    assert task['product'] == '产品A' and task['operator'] == '张工'
    assert task['selected_group'] == 13 and task['resume_required'] == 1
    assert task['status'] == '调测中'
    assert legacy.record_signature(store.get_batch(task['id'])) == legacy.record_signature(batch)
    saved = store.records(task['id'])
    assert [legacy.record_signature(r) for r in saved] == [legacy.record_signature(record)]
    assert saved[0].actual_levels == (101, 202, 303, 404, 505)
    assert store.job(task['id'])['finals'] == job['finals']
    assert store.get_draft(task['id'], 13) == (
        dict(path='待测.csv', column='2', actual=['12', '', '3', '', '']), True)
    assert {row['id']: row['status'] for row in store.summaries(task['id'])}[12] == '已确认'
    with store._connection() as db:
        row = db.execute('SELECT overlap,rmse,comparable FROM measurements').fetchone()
        assert tuple(row) == (record.comparison.overlap, record.comparison.relative_rmse, 1)
    recovery = store.preference(migration.IMPORT_RECOVERY_KEY)
    assert recovery[0]['inputs'] == state['inputs']
    assert recovery[0]['selected_batch'] == batch.identity
    assert recovery[0]['task_ids'] == {batch.identity: task['id']}


def test_repeat_multiplicity_digest_idempotence_and_immutable_preview(tmp_path, store, base):
    record = measurement(base)
    path = save(tmp_path, state_for(base, (record, record)))
    preview = migration.preview_record(path, store)
    # Public display data is deliberately not a writable import specification.
    preview['state']['records'] = ()
    preview['state']['inputs']['measured_path'] = 'tampered'
    assert migration.import_preview(store, preview)['added_measurements'] == 2
    first = snapshot(store)
    assert migration.import_preview(store, preview) == dict(added_tasks=0, added_measurements=0, skipped=2)
    assert snapshot(store) == first
    again = migration.preview_record(path, store)
    assert again['summary']['already_imported'] and again['summary']['added_measurements'] == 0
    larger = state_for(base, (record, record, record))
    result = import_state(tmp_path, store, larger, 'larger.json')
    assert result == dict(added_tasks=0, added_measurements=1, skipped=2)
    task = only_task(store)
    assert len(store.records(task['id'])) == 3
    with store._connection() as db:
        assert db.execute('SELECT COUNT(DISTINCT id) FROM measurements').fetchone()[0] == 3
        assert db.execute('SELECT COUNT(DISTINCT payload) FROM measurements').fetchone()[0] == 1
    smaller = state_for(base, (record,))
    assert import_state(tmp_path, store, smaller, 'smaller.json')['skipped'] == 1
    assert len(store.records(task['id'])) == 3


@pytest.mark.parametrize('field', [
    'standard', 'anchor_measured', 'anchor_levels', 'anchor_comparison', 'curves',
    'mode', 'optimization', 'base_group', 'custom_group', 'group_position', 'device',
])
def test_conflicts_reported_and_commit_atomic(tmp_path, store, base, field):
    batch = groups.extend_batch(api, base, 'after', (None,), use_saved_reference=True)
    production = workflow.empty_production()
    production['jobs'][batch.identity] = dict(device='LOCAL')
    import_state(tmp_path, store, state_for(batch, production=production), 'initial.json')
    if field in ('standard', 'anchor_measured'):
        spectrum = getattr(batch, field)
        incoming = replace(batch, **{field: replace(spectrum, intensities=spectrum.intensities * 1.01)})
    elif field == 'anchor_levels':
        incoming = replace(batch, anchor_levels=(651, *batch.anchor_levels[1:]))
    elif field == 'anchor_comparison':
        incoming = replace(batch, anchor_comparison=replace(batch.anchor_comparison, overlap=98.))
    elif field == 'curves':
        key, curve = batch.curves[0]
        spectrum = replace(curve.spectra[0], intensities=curve.spectra[0].intensities * 1.01)
        incoming = replace(batch, curves=((key, replace(curve, spectra=(spectrum, *curve.spectra[1:]))),
                                         *batch.curves[1:]))
    elif field == 'mode':
        incoming = replace(batch, mode='原始强度')
    elif field == 'optimization':
        info = opt.OptimizationInfo(opt.OPTIMIZED, opt.parse_targets(opt.DEFAULT_TARGETS),
                                    (1.,) * 5, 0., 1., 1., False, 90., ())
        incoming = replace(batch, optimization=info)
    elif field == 'base_group':
        incoming = replace(batch, groups=(replace(batch.groups[0], model_note='conflict'), *batch.groups[1:]))
    elif field == 'custom_group':
        incoming = replace(batch, groups=(*batch.groups[:-1],
                                         replace(batch.groups[-1], custom_identity='f' * 32)))
    elif field == 'group_position':
        incoming = replace(batch, groups=(batch.groups[-1], *batch.groups[:-1]))
    else:
        incoming = batch
        production['jobs'][batch.identity]['device'] = 'OTHER-DEVICE'
    novel = replace(base, identity='must-not-leak')
    state = state_for(production=production)
    state['batches'] = (novel, incoming)
    path = save(tmp_path, state, 'conflict.json')
    before = snapshot(store)
    preview = migration.preview_record(path, store)
    assert preview['conflicts']
    assert snapshot(store) == before
    preview['conflicts'].clear()  # Commit must independently check local state.
    with pytest.raises(ValueError, match='冲突'):
        migration.import_preview(store, preview)
    assert snapshot(store) == before


def test_prepend_append_merges_both_directions_and_keeps_local_draft(tmp_path, store, base):
    state = state_for(base, (measurement(base),))
    state['drafts'] = {base.identity: {1: ('old.csv', '', ('1',) * 5)}}
    import_state(tmp_path, store, state)
    task = only_task(store)
    local_draft = dict(path='newer.csv', column='5', actual=['222', '', '', '', ''])
    store.save_draft(task['id'], 1, local_draft)
    store.select_group(task['id'], 8)
    extended = groups.extend_batch(api, base, 'before', (None,), use_saved_reference=True)
    extended = groups.extend_batch(api, extended, 'after', (None,), use_saved_reference=True)
    state['batches'] = (extended,)
    state['records'] += (measurement(extended, 12),)
    path = save(tmp_path, state, 'extended.json')
    preview = migration.preview_record(path, store)
    assert not preview['conflicts'] and preview['summary']['preserved_drafts'] == 1
    migration.import_preview(store, preview)
    saved = store.get_batch(task['id'])
    assert groups.group_ids(saved) == (12, *range(1, 12), 13)
    assert saved.groups[0].custom_identity == extended.groups[0].custom_identity
    assert store.get_task(task['id'])['selected_group'] == 8
    assert store.get_draft(task['id'], 1) == (local_draft, True)
    import_state(tmp_path, store, state_for(base), 'older.json')
    assert groups.group_ids(store.get_batch(task['id'])) == groups.group_ids(extended)


def test_cancel_before_transaction_and_after_first_batch_rolls_everything_back(tmp_path, store, base, monkeypatch):
    production = template_state(base)
    state = state_for(production=production)
    state['batches'] = (base, replace(base, identity='second-batch'))
    preview = migration.preview_record(save(tmp_path, state), store)
    before = snapshot(store)
    with pytest.raises(migration.ImportCancelled):
        migration.preview_record(preview['path'], store, cancel=lambda: True)
    with pytest.raises(migration.ImportCancelled):
        migration.import_preview(store, preview, cancel=lambda: True)
    assert snapshot(store) == before
    progressed = []
    event = store._event
    def observe(*args, **kwargs):
        event(*args, **kwargs)
        progressed.append(args[1])
    monkeypatch.setattr(store, '_event', observe)
    with pytest.raises(migration.ImportCancelled):
        migration.import_preview(store, preview, cancel=lambda: bool(progressed))
    assert len(progressed) == 1
    assert snapshot(store) == before  # Including templates, blobs, events and imports.


def test_storage_failure_rolls_back_every_table(tmp_path, store, base, monkeypatch):
    state = state_for(production=template_state(base))
    state['batches'] = (base, replace(base, identity='second'))
    preview = migration.preview_record(save(tmp_path, state), store)
    before = snapshot(store)
    put = store._put
    def fail_second(db, value):
        if isinstance(value, gt.TransferBatch) and value.identity == 'second':
            raise OSError('disk failure')
        return put(db, value)
    monkeypatch.setattr(store, '_put', fail_second)
    with pytest.raises(OSError, match='disk failure'):
        migration.import_preview(store, preview)
    assert snapshot(store) == before


def test_commit_rechecks_conflicts_created_after_preview(tmp_path, store, base):
    preview = migration.preview_record(save(tmp_path, state_for(base)), store)
    changed = replace(base, anchor_levels=(651, *base.anchor_levels[1:]))
    task = store.create_task(dict(device='LOCAL'))
    store.attach_batch(task['id'], changed, task['revision'])
    before = snapshot(store)
    with pytest.raises(ValueError, match='基准冲突'):
        migration.import_preview(store, preview)
    assert snapshot(store) == before


def test_source_change_and_preview_byte_change_rejected(tmp_path, store, base):
    path = save(tmp_path, state_for(base))
    preview = migration.preview_record(path, store)
    original = path.read_bytes()
    before = snapshot(store)
    path.write_bytes(original + b' ')
    with pytest.raises(ValueError, match='源文件已改变'):
        migration.import_preview(store, preview)
    assert path.read_bytes() == original + b' ' and snapshot(store) == before
    path.write_bytes(original)
    preview['_source_bytes'] += b' '
    with pytest.raises(ValueError, match='预览无效'):
        migration.import_preview(store, preview)
    assert snapshot(store) == before


def test_source_changes_while_importing_roll_back_all_writes(tmp_path, store, base, monkeypatch):
    path = save(tmp_path, state_for(base))
    preview = migration.preview_record(path, store)
    before = snapshot(store)
    event = store._event
    def change_source(*args, **kwargs):
        event(*args, **kwargs)
        path.write_bytes(preview['_source_bytes'] + b' ')
    monkeypatch.setattr(store, '_event', change_source)
    with pytest.raises(ValueError, match='源文件已改变'):
        migration.import_preview(store, preview)
    assert snapshot(store) == before
    assert path.read_bytes() == preview['_source_bytes'] + b' '


def test_cancellation_after_import_marker_rolls_back_recovery_too(tmp_path, store, base, monkeypatch):
    preview = migration.preview_record(save(tmp_path, state_for(base)), store)
    before = snapshot(store)
    connection = store._connection
    reached_marker = []
    @contextmanager
    def observe(*, write=False):
        with connection(write=write) as db:
            db.set_trace_callback(lambda sql: reached_marker.append(True)
                                  if sql.startswith('INSERT INTO imports') else None)
            yield db
    monkeypatch.setattr(store, '_connection', observe)
    with pytest.raises(migration.ImportCancelled):
        migration.import_preview(store, preview, cancel=lambda: bool(reached_marker))
    assert reached_marker and snapshot(store) == before


def old_schema(path, state, schema):
    payload = legacy.encode(state)
    def visit(value):
        if isinstance(value, dict):
            name = value.get('type')
            if schema < 5 and name == 'TransferGroup':
                value['fields'].pop('custom_identity')
            if schema == 1:
                if name in ('TransferBatch', 'TransferGroup'):
                    value['fields'].pop('optimization')
                if name == 'TransferBatch':
                    value['fields'].pop('refinements')
            if schema == 2 and name in ('OptimizationInfo', 'GroupFit'):
                value['fields'].pop('fixed_orange')
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(payload)
    digest = hashlib.sha256(legacy._json(payload).encode('utf-8')).hexdigest()
    path.write_text(json.dumps(dict(schema=schema, sha256=digest, payload=payload)), encoding='utf-8')


@pytest.mark.parametrize('schema', range(1, 6))
def test_schemas_one_through_five(tmp_path, store, base, optimized, schema):
    batch = base if schema == 1 else optimized
    record = measurement(batch, 3)
    state = state_for(batch, (record,))
    state['inputs'] = legacy_defaults()
    state['inputs']['transfer_method'] = opt.LEGACY if schema == 1 else opt.OPTIMIZED
    path = tmp_path / f'v{schema}.json'
    old_schema(path, state, schema)
    original = path.read_bytes()
    reference = session_import.load_record(path, api, legacy_defaults())
    preview = migration.preview_record(path, store)
    assert migration.import_preview(store, preview)['added_measurements'] == 1
    imported = store.get_batch(only_task(store)['id'])
    assert legacy.record_signature(imported) == legacy.record_signature(reference['batches'][0])
    assert path.read_bytes() == original
    if schema == 1:
        assert preview['state']['inputs']['transfer_method'] == opt.LEGACY
        assert imported.optimization is None
    else:
        assert imported.optimization.targets == optimized.optimization.targets
        assert imported.optimization.fixed_orange == ()


@pytest.mark.parametrize('old', [False, True])
def test_complete_exports_keep_calibration_repeats_actuals_and_approvals(tmp_path, store, base, old):
    record = measurement(base, 3)
    production = workflow.empty_production()
    production['jobs'][base.identity] = workflow.confirm_group(
        base, 3, workflow.group_records(base, (record, record)), dict(device='EXPORT'))
    production['positions'][base.identity] = 3
    path = gt.export_transfer_session(
        tmp_path / 'export', (base,), (record, record), production=production) / '完整记录.json'
    if old:
        doc = json.loads(path.read_bytes())
        doc['batches'][0].pop('optimization')
        doc['batches'][0].pop('refinements')
        for group in doc['batches'][0]['groups']:
            group.pop('optimization')
            group.pop('custom_identity')
        path.write_text(json.dumps(doc), encoding='utf-8')
    original = path.read_bytes()
    preview = migration.preview_record(path, store)
    reference = session_import.load_record(path, api, legacy_defaults())
    migration.import_preview(store, preview)
    task = only_task(store)
    assert legacy.record_signature(store.get_batch(task['id'])) == legacy.record_signature(reference['batches'][0])
    assert len(store.records(task['id'])) == 2
    assert store.job(task['id'])['finals'] == production['jobs'][base.identity]['finals']
    assert store.get_draft(task['id'], 3)[1] is False
    assert path.read_bytes() == original
    # Import the native session of the same batch as well: archive descriptions
    # differ, but the actual baseline must remain compatible.
    assert not migration.preview_record(save(tmp_path, state_for(base, (record, record))), store)['conflicts']


def test_fixed_orange_export_and_refinement_history(tmp_path, store, base):
    batch = opt.predict_optimized(api, dict(base.curves), base.standard, base.anchor_measured,
                                 ANCHOR, confirmed=True, method=opt.FIXED_A)
    batch = groups.extend_batch(api, batch, 'after', (1000,), use_saved_reference=True)
    record = measurement(batch, 12)
    step = opt.refine_measurement(api, batch, 12, record.measured, record.actual_levels,
                                 use_saved_reference=True)
    batch = replace(batch, refinements=(step,))
    path = gt.export_transfer_session(tmp_path / 'fixed', (batch,), (record,)) / '完整记录.json'
    preview = migration.preview_record(path, store)
    migration.import_preview(store, preview)
    saved = store.get_batch(only_task(store)['id'])
    assert saved.optimization.fixed_orange == batch.optimization.fixed_orange
    assert saved.groups[-1].custom_identity == batch.groups[-1].custom_identity
    assert legacy.record_signature(saved.refinements) == legacy.record_signature(batch.refinements)


def test_imported_task_requires_resume_acknowledgement(tmp_path, store, base):
    record = measurement(base, 3)
    import_state(tmp_path, store, state_for(base, (record,)))
    task = only_task(store)
    assert task['device'] == '未绑定设备'
    with pytest.raises(ValueError, match='确认'):
        store.commit_measurement(task['id'], record, task['revision'], {})
    with pytest.raises(ValueError, match='确认'):
        store.confirm(task['id'], 3, task['revision'])
    with pytest.raises(ValueError, match='设备编号'):
        store.acknowledge_resume(task['id'])
    store.acknowledge_resume(task['id'], 'ACTUAL-DEVICE')
    assert store.get_task(task['id'])['resume_required'] == 0
    # New historical data must re-arm the guard after an earlier acknowledgement.
    import_state(tmp_path, store, state_for(base, (record, record)), 'additional.json')
    assert store.get_task(task['id'])['resume_required'] == 1


def test_completed_local_task_is_never_mutated(tmp_path, store, base):
    records = tuple(measurement(base, n) for n in groups.group_ids(base) if n != 3)
    state = state_for(base, records)
    import_state(tmp_path, store, state)
    task = only_task(store)
    store.acknowledge_resume(task['id'], 'COMPLETED')
    for n in groups.group_ids(base):
        store.confirm(task['id'], n, store.get_task(task['id'])['revision'])
    store.complete(task['id'], store.get_task(task['id'])['revision'])
    task_before = store.get_task(task['id'])
    job_before = store.job(task['id'])
    state['drafts'] = {base.identity: {1: ('older.csv', '', ('',) * 5)}}
    import_state(tmp_path, store, state, 'older-copy.json')
    assert store.get_task(task['id']) == task_before
    assert store.job(task['id']) == job_before
    assert store.get_draft(task['id'], 1) == (None, False)
    state['records'] += (records[0],)
    preview = migration.preview_record(save(tmp_path, state, 'extra.json'), store)
    assert '已完成' in preview['conflicts'][0]
    before = snapshot(store)
    with pytest.raises(ValueError, match='已完成'):
        migration.import_preview(store, preview)
    assert snapshot(store) == before


def test_identical_new_acquisition_does_not_reuse_local_confirmation(tmp_path, store, base):
    record = measurement(base, 3)
    import_state(tmp_path, store, state_for(base, (record,)))
    task = only_task(store)
    store.acknowledge_resume(task['id'], 'SN')
    store.confirm(task['id'], 3, store.get_task(task['id'])['revision'])
    import_state(tmp_path, store, state_for(base, (record, record)), 'repeated.json')
    assert '3' not in store.job(task['id'])['finals']
    # A different file containing only the older occurrence cannot reconfirm
    # the newer acquisition, even though their signatures are identical.
    metadata = workflow.empty_production()
    metadata['jobs'][base.identity] = workflow.confirm_group(
        base, 3, workflow.group_records(base, (record,)), dict(device='SN'))
    import_state(tmp_path, store, state_for(base, (record,), production=metadata), 'old-final.json')
    assert '3' not in store.job(task['id'])['finals']


def test_templates_are_safe_versioned_service_snapshots_and_no_batch_recovery(tmp_path, store, base):
    production = template_state(base)
    # Legacy validator allows top-level extras, but templates must not carry DUT data.
    production['templates']['产品A']['calibration'] = dict(base.curves)
    production['templates']['产品A']['actual'] = ANCHOR
    state = state_for(production=production)
    state['inputs'] = {**legacy_defaults(), 'transfer_anchor_path': '待准备.csv',
                       'calibration_paths': {'orange': 'orange.csv'},
                       'transfer_anchor_levels.orange': '123',
                       'calibration_mapping_vars.orange': '173,500'}
    local = store.save_template_draft('产品A', template_for(base))
    store.publish_template(local)
    before = store.template(local)
    import_state(tmp_path, store, state)
    assert not store.list_tasks()
    assert legacy.record_signature(before['standard']) == legacy.record_signature(store.template(local)['standard'])
    recovery = store.preference(migration.IMPORT_RECOVERY_KEY)[0]
    value = store.template(recovery['template_id'])
    assert set(value) == {'standard', 'settings', 'layout'}
    assert value['standard'].input_file is None
    assert set(value['settings']) == {'anchor_group', 'mode', 'method', 'alignment_sample', 'allow_low',
                                     'minimum_overlap', 'targets'}
    assert value['settings']['method'] == opt.LEGACY
    assert value['layout'] == groups.layout_for(base)
    assert recovery['template_id'] == local  # Settings dictionary order is immaterial.
    assert recovery['job']['device'] == 'NEXT-001'
    assert recovery['inputs'] == state['inputs']
    assert recovery['preparation']['actual'] == ['123', '', '', '', '']
    assert recovery['preparation']['calibration']['orange'] == ['orange.csv', '173,500']
    assert recovery['preparation']['confirmed'] is False
    count = len(store.templates())
    import_state(tmp_path, store, state, 'copy.json')
    assert len(store.templates()) == count
    changed = deepcopy(state)
    standard = production['templates']['产品A']['standard']
    changed['production']['templates']['产品A']['standard'] = replace(standard, intensities=standard.intensities * .9)
    import_state(tmp_path, store, changed, 'different-template.json')
    assert len(store.templates()) == count + 1
    assert store.preference(migration.IMPORT_RECOVERY_KEY)[0] == recovery


def test_matching_template_names_get_distinct_versions_and_correct_task_binding(tmp_path, store, base):
    local = store.save_template_draft('产品A', template_for(base))
    store.publish_template(local)
    production = template_state(base)
    source = production['templates']['产品A']['standard']
    production['templates']['产品A']['standard'] = replace(source, intensities=source.intensities * 1.1)
    production['jobs'][base.identity] = dict(device='SN-TEMPLATE', template='产品A')
    import_state(tmp_path, store, state_for(base, production=production))
    task = only_task(store)
    assert task['template_id'] != local and task['template'] == '产品A v2'
    assert legacy.record_signature(store.template(local)['standard']) == legacy.record_signature(source)
    assert legacy.record_signature(store.template(task['template_id'])['standard']) == legacy.record_signature(
        production['templates']['产品A']['standard'])


def test_recovery_survives_missing_original_csv_files(tmp_path, store):
    batch = make_batch(setup_curves(tmp_path / 'portable'), mode=gt.MATLAB_MODE)
    record = measurement(batch)
    path = save(tmp_path, state_for(batch, (record,)))
    for source in batch.snapshots:
        Path(source.path).unlink(missing_ok=True)
    migration.import_preview(store, migration.preview_record(path, store))
    task = only_task(store)
    assert legacy.record_signature(store.get_batch(task['id'])) == legacy.record_signature(batch)
    assert legacy.record_signature(store.records(task['id'])[0]) == legacy.record_signature(record)


@pytest.mark.parametrize('kind', ['session', 'empty-export', 'old-empty'])
def test_blank_and_old_inputs_only_documents(tmp_path, store, kind):
    state = state_for()
    if kind == 'session':
        path = save(tmp_path, state)
    elif kind == 'empty-export':
        path = gt.export_transfer_session(tmp_path / 'empty', (), ()) / '完整记录.json'
    else:
        state['inputs'] = dict(transfer_anchor_path='old.csv', measured_path='measurement.csv')
        path = tmp_path / 'schema1.json'
        old_schema(path, state, 1)
    original = path.read_bytes()
    preview = migration.preview_record(path, store)
    assert preview['summary']['tasks'] == 0 and not preview['conflicts']
    assert migration.import_preview(store, preview) == dict(added_tasks=0, added_measurements=0, skipped=0)
    assert not store.list_tasks() and path.read_bytes() == original
    recovery = store.preference(migration.IMPORT_RECOVERY_KEY)[0]
    assert recovery['inputs'] == preview['state']['inputs']


@pytest.mark.parametrize('kind', ['checksum', 'schema', 'draft', 'input', 'reference', 'truncated', 'unrelated'])
def test_invalid_sources_leave_source_and_store_untouched(tmp_path, store, base, kind):
    state = state_for(base)
    if kind == 'draft':
        state['drafts'] = {base.identity: {1: ('bad.csv', '', ('1',))}}
    elif kind == 'input':
        state['inputs'] = {'calibration_paths': ['invalid']}
    elif kind == 'reference':
        state['records'] = (replace(measurement(base), batch_id='missing'),)
    path = save(tmp_path, state)
    if kind in ('checksum', 'schema'):
        doc = json.loads(path.read_bytes())
        doc['sha256' if kind == 'checksum' else 'schema'] = 'x'
        path.write_text(json.dumps(doc), encoding='utf-8')
    elif kind == 'truncated':
        path.write_text('{"schema":', encoding='utf-8')
    elif kind == 'unrelated':
        path.write_text('{"other":true}', encoding='utf-8')
    original, before = path.read_bytes(), snapshot(store)
    with pytest.raises(ValueError):
        migration.preview_record(path, store)
    assert path.read_bytes() == original and snapshot(store) == before


def test_uncomparable_record_not_assigned_an_invented_score(tmp_path, store, base):
    record = measurement(base, comparison=None, note='insufficient range')
    import_state(tmp_path, store, state_for(base, (record,)))
    with store._connection() as db:
        assert tuple(db.execute('SELECT overlap,rmse,comparable FROM measurements').fetchone()) == (None, None, 0)


def test_import_uses_one_write_transaction(tmp_path, store, base, monkeypatch):
    connections = []
    connection = store._connection
    @contextmanager
    def observe(*, write=False):
        connections.append(write)
        with connection(write=write) as db:
            yield db
    monkeypatch.setattr(store, '_connection', observe)
    preview = migration.preview_record(save(tmp_path, state_for(base)), store)
    assert connections == [False]
    connections.clear()
    migration.import_preview(store, preview)
    assert connections == [True]


def test_migration_import_does_not_load_tk_qt_or_scipy():
    code = """
import importlib.abc
import sys
class BlockGUI(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname.split('.')[0] in ('tkinter', 'PySide6', 'scipy'):
            raise AssertionError('unexpected import: ' + fullname)
sys.meta_path.insert(0, BlockGUI())
import production_migration as m
assert m.preview is m.preview_record
assert m.commit_preview is m.import_preview
"""
    completed = subprocess.run([sys.executable, '-B', '-c', code], text=True, capture_output=True,
                               cwd=Path(__file__).resolve().parents[1], timeout=30)
    assert completed.returncode == 0, completed.stderr
