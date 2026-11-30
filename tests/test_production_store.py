"""Transactional production contracts with synthetic spectra and no GUI imports."""
from contextlib import contextmanager
from copy import deepcopy
import csv
from dataclasses import replace
import hashlib
import importlib.abc
import json
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import zlib

import numpy as np
import pytest

import custom_groups as groups
import group_optimization as opt
import group_transfer as gt
import production_service as service
from production_store import DB_VERSION, ProductionStore
from session_store import encode, record_signature
import spectral_core as api
from calibration_groups import GROUP_CHANNELS


ANCHOR = (650, 320, 510, 140, 33)


@pytest.fixture(autouse=True)
def headless_environment(tmp_path, monkeypatch):
    """Keep plotting caches/logs local to the test and forbid GUI dependencies."""
    monkeypatch.setenv('MPLBACKEND', 'Agg')
    monkeypatch.setenv('MPLCONFIGDIR', str(tmp_path / 'mpl'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setenv('FIVECOLOR_DIAGNOSTIC_DIR', str(tmp_path / 'logs'))

    class NoGUI(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, *args):
            if fullname.split('.')[0] in {
                    'tkinter', '_tkinter', 'PySide6', 'PyQt6', 'PyQt5',
                    'five_color_reconstruction_tool', 'production_ui'}:
                raise AssertionError('GUI dependency in headless test: ' + fullname)

    monkeypatch.setattr(sys, 'meta_path', [NoGUI(), *sys.meta_path])


@pytest.fixture(scope='module')
def curves(tmp_path_factory):
    # Same synthetic level-dependent Gaussian shapes as the migration fixtures,
    # built here to avoid importing their historical GUI test dependencies.
    folder = tmp_path_factory.mktemp('store-calibration')
    wave = np.linspace(380., 780., 101)
    peaks = dict(violet=421, blue=452, green=529, orange=603, red=635)
    result = {}
    for key, alias, _, requested in GROUP_CHANNELS:
        levels = tuple(reversed(requested))
        spectra = []
        for level in levels:
            index = requested.index(level)
            spectra.append(level / max(requested) * np.exp(
                -.5 * ((wave - peaks[key] - index * .07) / (10 + index * .2)) ** 2))
        path = folder / f'{alias}.csv'
        header = ('No,' + ','.join(f'PWM={p}' for p in levels)
                  + '\n单位,' + ','.join(['mW/nm'] * len(levels)))
        np.savetxt(path, np.column_stack([wave, *spectra]), delimiter=',',
                   header=header, comments='', encoding='utf-8')
        result[key] = api.load_calibration_csv(path, expected_color=key)
    return result


def make_batch(curves, mode=gt.MATLAB_MODE):
    measured = gt.model_spectrum(api, curves, ANCHOR)
    return gt.predict_groups(api, curves, measured, measured, ANCHOR,
                             mode=mode, alignment_sample=57, confirmed=True)


@pytest.fixture(scope='module')
def base(curves):
    return make_batch(curves)


@pytest.fixture
def store(tmp_path):
    return ProductionStore(tmp_path / 'records.sqlite3')


def attach(store, batch, device='SN-001', **kwargs):
    task = store.create_task(dict(device=device, product='Synthetic product',
                                 work_order='TEST-WO', operator='Test operator'), **kwargs)
    return store.attach_batch(task['id'], batch, task['revision'])


def measurement(batch, number=1, **changes):
    record = gt.record_measurement(api, batch, number, batch.anchor_measured, ANCHOR,
                                   use_saved_reference=True)
    return replace(record, **changes)


def test_confirmation_and_completion_decode_latest_only(store, base, monkeypatch):
    task = attach(store, base)
    identity = task['id']
    for group in base.groups:
        if group.number == 3:
            continue
        for i in range(2):
            commit(store, identity, measurement(base, group.number, created_at=f'2026-09-27T12:00:0{i}'))
    def unexpected(*args):
        pytest.fail('confirmation/completion decoded complete acquisition history')
    monkeypatch.setattr(store, '_records', unexpected)
    for group in base.groups:
        store.confirm(identity, group.number, revision(store, identity))
    store.complete(identity, revision(store, identity))
    assert store.get_task(identity)['status'] == '已完成'
    with store._connection() as db:
        assert db.execute('SELECT COUNT(*) FROM measurements').fetchone()[0] == 20


def revision(store, task_id):
    return store.get_task(task_id)['revision']


@pytest.mark.parametrize(('number', 'method'), [
    (1, opt.OPTIMIZED), (4, opt.LEGACY), (5, opt.FIXED_A), (11, opt.OPTIMIZED)])
def test_selected_standard_group_survives_prediction_and_storage(store, curves, number, method):
    from group_measurement_report import select_measurements
    measured = gt.model_spectrum(api, curves, ANCHOR)
    options = dict(anchor_group=number, alignment_sample=57, confirmed=True)
    if method == opt.LEGACY:
        batch = gt.predict_groups(api, curves, measured, measured, ANCHOR, mode=gt.MATLAB_MODE, **options)
    else:
        batch = opt.predict_optimized(api, curves, measured, measured, ANCHOR, method=method, **options)
    channels = groups.get_group(batch, number).channels
    assert tuple(c.suggested for c in channels) == ANCHOR
    assert all(c.ratio == 1 for c in channels)
    assert f'第{number}组' in batch.anchor_comparison.reference_name
    if method == opt.OPTIMIZED:
        assert batch.optimization.targets[number-1] == 1
    if method == opt.FIXED_A:
        assert batch.groups[2].channels[0].suggested == GROUP_CHANNELS[0][3][2]
    batch = groups.extend_batch(api, batch, 'before', (None,))
    task = attach(store, batch)
    assert service.template_for(store.get_batch(task['id']))['settings']['anchor_group'] == number
    assert store.latest_acquisition(task['id'], 3) == (None, '')
    assert store.latest_acquisition(task['id'], number) == (None, 'anchor')
    store.confirm(task['id'], number, revision(store, task['id']), expected_token='anchor')
    assert [(r['id'], r['number']) for r in store.summaries(task['id']) if r['status'] == '已确认'] == [(number, number+1)]
    rows = select_measurements(api, batch, ())
    assert [(r.number, r.actual) for r in rows if r.measured is not None] == [(number, ANCHOR)]


def commit(store, task_id, record, draft=None):
    return store.commit_measurement(task_id, record, revision(store, task_id),
                                    {} if draft is None else draft)


def database_snapshot(store):
    """Includes blobs, row identities, revisions, confirmations and audit events."""
    with store._connection() as db:
        return '\n'.join(db.iterdump())


def write_spectrum(path, spectrum):
    np.savetxt(path, np.column_stack([spectrum.wavelengths, spectrum.intensities]),
               delimiter=',', header='No,Intensity\n单位,mW/nm', comments='', encoding='utf-8')
    return str(path)


@pytest.fixture
def ready_task(store, base):
    task = attach(store, base)
    for number in groups.group_ids(base):
        if number != 3:
            commit(store, task['id'], measurement(base, number))
        store.confirm(task['id'], number, revision(store, task['id']))
    assert all(row['status'] == '已确认' for row in store.summaries(task['id']))
    return store.get_task(task['id'])


def test_task_template_versions_and_rounds_are_isolated(store, base):
    template = service.template_for(base)
    first = store.save_template_draft('Product', template)
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='已发布'):
        store.create_task(dict(device='SN-DRAFT'), first)
    assert database_snapshot(store) == before
    store.publish_template(first)
    original_template = encode(store.template(first))
    task_a = attach(store, base, template_id=first)
    draft = dict(path='a.csv', column='2', actual=['650', '', '0', '', '33'])
    store.save_draft(task_a['id'], 1, draft)
    store.select_group(task_a['id'], 8)
    store.confirm(task_a['id'], 3, revision(store, task_a['id']))

    template['standard'] = replace(base.standard, intensities=base.standard.intensities * .8)
    template['settings']['alignment_sample'] = 58
    second = store.save_template_draft('Product', template)
    store.publish_template(second)
    task_b = store.create_task(dict(device='SN-002'), second)
    assert task_b['template'] == 'Product v2'
    assert task_b['batch_id'] is None and task_b['selected_group'] is None
    assert task_b['preparation'] == {} and store.get_batch(task_b['id']) is None
    assert store.records(task_b['id']) == ()
    assert store.get_draft(task_b['id'], 1) == (None, False)
    assert store.job(task_b['id'])['finals'] == {}
    assert store.job(task_b['id'])['pending'] == []
    assert store.get_task(task_a['id'])['template'] == 'Product v1'
    assert encode(store.template(first)) == original_template
    loaded = store.template(first)
    loaded['settings']['alignment_sample'] = 1
    loaded['layout'][0]['base'] = 99
    assert encode(store.template(first)) == original_template
    assert set(store.template(second)) == {'standard', 'settings', 'layout'}
    assert [row['version'] for row in store.templates()] == [2, 1]

    batch_b = replace(base, identity='batch-for-second-device')
    task_b = store.attach_batch(task_b['id'], batch_b, task_b['revision'])
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='不存在的批次'):
        commit(store, task_b['id'], measurement(base))
    assert database_snapshot(store) == before
    commit(store, task_b['id'], measurement(batch_b))
    assert store.records(task_a['id']) == ()
    assert store.get_draft(task_a['id'], 1) == (draft, True)
    assert store.get_task(task_a['id'])['selected_group'] == 8
    assert set(store.job(task_a['id'])['finals']) == {'3'}

    rework = store.create_task(dict(device=task_a['device']), first, task_a['id'])
    assert (rework['run_number'], rework['parent_id']) == (2, task_a['id'])
    assert rework['batch_id'] is None and store.records(rework['id']) == ()
    assert store.job(rework['id'])['finals'] == {}
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='同一设备'):
        store.create_task(dict(device='OTHER'), first, task_a['id'])
    assert database_snapshot(store) == before


@pytest.mark.parametrize('extra', ['calibration', 'actual', 'drafts'])
def test_template_rejects_device_data_atomically(store, base, extra):
    value = {**service.template_for(base), extra: ANCHOR}
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='本台'):
        store.save_template_draft('Unsafe', value)
    assert database_snapshot(store) == before


def test_batch_identity_cannot_be_shared_or_replaced_in_place(store, base):
    first = attach(store, base)
    second = store.create_task(dict(device='SN-002'))
    before = database_snapshot(store)
    with pytest.raises(sqlite3.IntegrityError):
        store.attach_batch(second['id'], base, second['revision'])
    assert database_snapshot(store) == before
    with pytest.raises(ValueError, match='已存在'):
        store.attach_batch(first['id'], replace(base, identity='replacement'), first['revision'])
    assert database_snapshot(store) == before
    with pytest.raises(ValueError, match='不可原地替换'):
        store.save_preparation(first['id'], {'actual': list(ANCHOR)})
    assert database_snapshot(store) == before
    with pytest.raises(ValueError, match='不属于本台'):
        store.replace_batch(first['id'], replace(base, identity='foreign'), first['revision'])
    assert database_snapshot(store) == before


@pytest.mark.parametrize('unknown', ['', ' ', None])
def test_service_unknown_level_is_rejected_but_explicit_zero_is_saved(
        store, base, tmp_path, unknown):
    task = attach(store, base)
    path = write_spectrum(tmp_path / 'measured.csv', base.anchor_measured)
    values = dict(path=path, column='', actual=[unknown, '320', '510', '140', '33'])
    store.save_draft(task['id'], 3, values)
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='实际档位'):
        service.compare_measurement(store.get_batch(task['id']), 3, values)
    assert database_snapshot(store) == before
    assert store.latest_record(task['id'], 3) is None
    assert store.get_draft(task['id'], 3) == (values, True)

    values['actual'][0] = '0'
    record = service.compare_measurement(store.get_batch(task['id']), 3, values)
    assert record.actual_levels == (0, 320, 510, 140, 33)
    assert record.comparison is not None
    assert not record.follows_suggestion
    commit(store, task['id'], record, values)
    assert store.latest_record(task['id'], 3).actual_levels == record.actual_levels
    assert store.get_draft(task['id'], 3) == (values, False)
    assert store.get_batch(task['id']).anchor_levels == ANCHOR
    with store._connection() as db:
        assert db.execute('SELECT COUNT(*) FROM measurements').fetchone()[0] == 1


def test_failed_commit_rolls_back_blobs_draft_confirmation_revision_and_event(
        store, base, monkeypatch):
    task = attach(store, base)
    record = measurement(base, 3)
    commit(store, task['id'], record, {'path': 'previous.csv'})
    store.confirm(task['id'], 3, revision(store, task['id']))
    draft = dict(path='unsaved.csv', column='', actual=list(map(str, ANCHOR)))
    store.save_draft(task['id'], 3, draft)
    before = database_snapshot(store)
    attempted = []
    original_event = store._event

    def disk_failure(db, task_id, kind, details=None):
        original_event(db, task_id, kind, details)
        if kind == '保存实测':
            # Fail after every mutation, including the audit event, has executed.
            attempted.append(db.execute('SELECT COUNT(*) FROM measurements').fetchone()[0])
            raise OSError('synthetic disk failure after measurement event')

    with monkeypatch.context() as patch:
        patch.setattr(store, '_event', disk_failure)
        with pytest.raises(OSError, match='synthetic disk failure'):
            commit(store, task['id'], replace(record, created_at='2026-01-02T03:04:05'), draft)
    assert attempted == [2]
    assert database_snapshot(store) == before
    assert database_snapshot(ProductionStore(store.path)) == before
    assert len(store.records(task['id'])) == 1
    assert store.get_draft(task['id'], 3) == (draft, True)
    assert set(store.job(task['id'])['finals']) == {'3'}

    commit(store, task['id'], record, draft)
    assert len(store.records(task['id'])) == 2
    assert store.get_draft(task['id'], 3) == (draft, False)
    assert store.job(task['id'])['finals'] == {}


def test_unserializable_draft_cannot_leave_a_phantom_measurement(store, base):
    task = attach(store, base)
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='JSON'):
        commit(store, task['id'], measurement(base), {'bad': float('nan')})
    assert database_snapshot(store) == before
    assert store.latest_record(task['id'], 1) is None


@pytest.mark.parametrize('operation', ['attach', 'replace', 'commit', 'confirm', 'complete'])
def test_stale_revision_from_another_store_rejects_all_mutations(store, base, operation):
    task = store.create_task(dict(device='STALE'))
    if operation != 'attach':
        task = store.attach_batch(task['id'], base, task['revision'])
    stale = task['revision']
    other = ProductionStore(store.path)
    if operation == 'attach':
        other.save_preparation(task['id'], {'actual': list(ANCHOR)})
    else:
        other.save_draft(task['id'], 3, {'path': 'newer-input.csv'})
    assert revision(store, task['id']) == stale + 1
    record = measurement(base, 3)
    operations = {
        'attach': lambda: store.attach_batch(task['id'], base, stale),
        'replace': lambda: store.replace_batch(task['id'], base, stale),
        'commit': lambda: store.commit_measurement(task['id'], record, stale, {}),
        'confirm': lambda: store.confirm(task['id'], 3, stale),
        'complete': lambda: store.complete(task['id'], stale),
    }
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='任务输入已改变'):
        operations[operation]()
    assert database_snapshot(store) == before


def test_unchanged_draft_is_idempotent_and_pending_transition_changes_revision(store, base):
    task = attach(store, base)
    value = dict(path='measurement.csv', column='', actual=['0', '', '510', '140', '33'])
    store.save_draft(task['id'], 1, value)
    before = database_snapshot(store)
    expected = revision(store, task['id'])
    for _ in range(3):
        store.save_draft(task['id'], 1, deepcopy(value))
    assert database_snapshot(store) == before
    store.save_draft(task['id'], 1, value, pending=False)
    assert revision(store, task['id']) == expected + 1
    assert store.get_draft(task['id'], 1) == (value, False)
    before = database_snapshot(store)
    store.save_draft(task['id'], 1, deepcopy(value), pending=False)
    assert database_snapshot(store) == before
    store.save_draft(task['id'], 1, value, pending=True)
    assert revision(store, task['id']) == expected + 2


def test_equal_measurements_are_independent_events_and_invalidate_confirmation(store, base):
    task = attach(store, base)
    record = measurement(base, 3)
    first = commit(store, task['id'], record)
    store.confirm(task['id'], 3, revision(store, task['id']))
    assert next(r for r in store.summaries(task['id']) if r['id'] == 3)['status'] == '已确认'
    previous_revision = revision(store, task['id'])
    second = commit(store, task['id'], record)
    assert first != second
    assert revision(store, task['id']) == previous_revision + 1
    assert [record_signature(r) for r in store.records(task['id'], 3)] == [
        record_signature(record), record_signature(record)]
    assert store.job(task['id'])['finals'] == {}
    assert next(r for r in store.summaries(task['id']) if r['id'] == 3)['status'] == '待确认'
    with store._connection() as db:
        rows = db.execute('SELECT id,payload,signature FROM measurements ORDER BY seq').fetchall()
        assert [row['id'] for row in rows] == [first, second]
        assert rows[0]['payload'] == rows[1]['payload']
        assert rows[0]['signature'] == rows[1]['signature']
        events = [json.loads(row[0]) for row in db.execute(
            "SELECT details FROM events WHERE kind='保存实测' ORDER BY seq")]
        assert [event['event'] for event in events] == [first, second]
    store.confirm(task['id'], 3, revision(store, task['id']))
    assert set(store.job(task['id'])['finals']) == {'3'}


def test_uncomparable_acquisition_has_no_invented_score_or_confirmation(store, base, tmp_path):
    task = attach(store, base)
    # Valid positive measurements can still lack the reference's alignment band.
    short = replace(base.anchor_measured, wavelengths=base.anchor_measured.wavelengths[:11],
                    intensities=base.anchor_measured.intensities[:11])
    values = dict(path=write_spectrum(tmp_path / 'short-band.csv', short),
                  actual=list(map(str, ANCHOR)))
    record = service.compare_measurement(base, 3, values)
    assert record.comparison is None and '不在两谱公共波段内' in record.note
    commit(store, task['id'], record, values)
    row = next(r for r in store.summaries(task['id']) if r['id'] == 3)
    assert row['overlap'] is None and row['status'] == '无法比较'
    with store._connection() as db:
        assert tuple(db.execute('SELECT overlap,rmse,comparable FROM measurements').fetchone()) == (
            None, None, 0)
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='可比较'):
        store.confirm(task['id'], 3, revision(store, task['id']))
    assert database_snapshot(store) == before


@pytest.mark.parametrize('number', [1, 3])
def test_pending_draft_blocks_confirmation_and_completion(store, base, ready_task, number):
    task_id = ready_task['id']
    draft = dict(path='edited.csv', actual=list(map(str, ANCHOR)))
    store.save_draft(task_id, number, draft)
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='输入已修改'):
        store.confirm(task_id, number, revision(store, task_id))
    with pytest.raises(ValueError, match='尚未确认'):
        store.complete(task_id, revision(store, task_id))
    assert database_snapshot(store) == before
    assert store.get_task(task_id)['status'] == '调测中'
    assert next(r for r in store.summaries(task_id) if r['id'] == number)['status'] == '输入未保存'
    commit(store, task_id, measurement(base, number), draft)
    with pytest.raises(ValueError, match='尚未确认'):
        store.complete(task_id, revision(store, task_id))
    store.confirm(task_id, number, revision(store, task_id))
    store.complete(task_id, revision(store, task_id))
    assert store.get_task(task_id)['status'] == '已完成'


@pytest.mark.parametrize('operation', [
    'preparation', 'attach', 'replace', 'draft', 'commit', 'confirm', 'resume', 'complete',
])
def test_completed_task_rejects_production_writes(store, base, ready_task, operation):
    task_id = ready_task['id']
    store.complete(task_id, ready_task['revision'])
    expected = revision(store, task_id)
    record = measurement(base, 3)
    operations = {
        'preparation': lambda: store.save_preparation(task_id, {'actual': [0] * 5}),
        'attach': lambda: store.attach_batch(task_id, replace(base, identity='new'), expected),
        'replace': lambda: store.replace_batch(task_id, base, expected),
        'draft': lambda: store.save_draft(task_id, 3, {'path': 'late.csv'}),
        'commit': lambda: store.commit_measurement(task_id, record, expected, {}),
        'confirm': lambda: store.confirm(task_id, 3, expected),
        'resume': lambda: store.acknowledge_resume(task_id, 'CHANGED-DEVICE'),
        'complete': lambda: store.complete(task_id, expected),
    }
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='已完成'):
        operations[operation]()
    assert database_snapshot(store) == before


def test_completed_task_group_browsing_does_not_write(store, ready_task):
    task_id = ready_task['id']
    store.complete(task_id, ready_task['revision'])
    completed = store.get_task(task_id)
    before = database_snapshot(store)
    # Browsing may be a no-op or explicitly refused, but cannot alter a closed task.
    try:
        store.select_group(task_id, 8)
    except ValueError as exc:
        assert '已完成' in str(exc)
    assert store.get_task(task_id)['selected_group'] == completed['selected_group'], (
        'select_group persisted a different group on a completed task')
    assert database_snapshot(store) == before


def test_report_selection_freezes_payload_ids_task_and_job_before_later_records(
        store, base, monkeypatch):
    task = attach(store, base)
    task_id = task['id']
    first = measurement(base, 3)
    commit(store, task_id, first)
    store.confirm(task_id, 3, revision(store, task_id))
    get = store._get

    def no_decode(*args):
        pytest.fail('report selection must not decode spectra')

    with monkeypatch.context() as patch:
        patch.setattr(store, '_get', no_decode)
        selection = store.report_selection(task_id)
    frozen = deepcopy(selection)
    assert len(selection['records']) == 1
    assert all(isinstance(key, str) and len(key) == 64
               for key in (selection['batch'], *selection['records']))
    with store._connection() as db:
        assert selection['records'] == tuple(row[0] for row in db.execute(
            'SELECT payload FROM measurements WHERE task_id=? ORDER BY seq', (task_id,)))
    second = replace(first, actual_levels=(651, *ANCHOR[1:]), created_at='2000-01-01T00:00:00')
    commit(store, task_id, second)  # Insertion order, not timestamp, determines latest.
    extended = service.add_groups(store.get_batch(task_id), 'before', (None,))
    store.replace_batch(task_id, extended, revision(store, task_id))
    store.save_draft(task_id, 1, {'path': 'later.csv'})
    assert selection == frozen
    before = database_snapshot(store)
    decoded = store.read_report_snapshot(task_id, selection)
    assert database_snapshot(store) == before
    report_id, snapshot = store.prepare_report(task_id, selection)
    assert encode(decoded) == encode(snapshot)
    assert snapshot['task'] == frozen['task'] and snapshot['job'] == frozen['job']
    assert not snapshot['final_only']
    assert groups.group_ids(snapshot['batch']) == groups.group_ids(base)
    assert [record_signature(r) for r in snapshot['records']] == [record_signature(first)]
    assert record_signature(store.latest_record(task_id, 3)) == record_signature(second)
    assert len(store.report_selection(task_id)['records']) == 2
    assert groups.group_ids(store.get_batch(task_id))[0] == 12
    with store._connection() as db:
        digest = db.execute('SELECT snapshot FROM reports WHERE id=?', (report_id,)).fetchone()[0]
        assert encode(get(db, digest)) == encode(snapshot)
    store.finish_report(report_id, path='synthetic-report.pdf')
    assert store.reports(task_id)[0]['state'] == '已生成'
    other = attach(store, replace(base, identity='other-report-batch'), device='OTHER')
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='不属于本台'):
        store.prepare_report(other['id'], selection)
    with pytest.raises(ValueError, match='不属于本台'):
        store.read_report_snapshot(other['id'], selection)
    assert database_snapshot(store) == before


def test_resume_required_for_completion_and_group_changes(store, base, ready_task):
    task_id = ready_task['id']
    with store._connection(write=True) as db:
        db.execute('UPDATE tasks SET resume_required=1 WHERE id=?', (task_id,))
    extended = service.add_groups(base, 'after', (None,))
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='确认'):
        store.complete(task_id, ready_task['revision'])
    with pytest.raises(ValueError, match='确认'):
        store.replace_batch(task_id, extended, ready_task['revision'])
    assert database_snapshot(store) == before
    store.acknowledge_resume(task_id)
    store.complete(task_id, revision(store, task_id))


def test_resume_cannot_relabel_bound_device(store, base):
    task = attach(store, base)
    before = database_snapshot(store)
    with pytest.raises(ValueError, match='设备'):
        store.acknowledge_resume(task['id'], 'ANOTHER')
    assert database_snapshot(store) == before


def test_report_selection_option_freezes_forms_and_pending_together(store, base, monkeypatch):
    task_id = attach(store, base)['id']
    store.save_draft(task_id, 1, {'path': 'new.csv', 'column': '2', 'actual': ['', 0, None, '3', '4']})
    commit(store, task_id, measurement(base, 3), {'path': 'saved.csv'})
    assert 'drafts' not in store.report_selection(task_id)
    with store._connection() as db:
        assert db.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
    expected = revision(store, task_id)
    other = ProductionStore(store.path)
    job = store._job
    def edit_after_job_read(db, task):
        frozen_job = job(db, task)
        other.save_draft(task_id, 1, {'path': 'later.csv'}, pending=False)
        return frozen_job
    monkeypatch.setattr(store, '_job', edit_after_job_read)
    selection = store.report_selection(task_id, include_drafts=True)
    assert revision(other, task_id) == expected + 1
    assert selection['task']['revision'] == expected
    assert selection['job']['pending'] == ['1']
    assert selection['drafts'] == {1: ('new.csv', '2', ('', '0', '', '3', '4')),
                                   3: ('saved.csv', '', ('',) * 5)}


@pytest.mark.parametrize('change', ['shrink', 'baseline', 'existing_group'])
def test_group_edit_preserves_existing_baseline_and_measurements(store, base, change):
    extended = service.add_groups(base, 'before', (None,))
    task = attach(store, extended)
    commit(store, task['id'], measurement(extended, 12))
    store.select_group(task['id'], 12)
    replacement = {'shrink': base, 'baseline': replace(extended, anchor_levels=(0,) * 5),
                   'existing_group': replace(extended, groups=(
                       *extended.groups[:-1], replace(extended.groups[-1], model_note='changed')
                   ))}[change]
    before = database_snapshot(store)
    with pytest.raises(ValueError):
        store.replace_batch(task['id'], replacement, revision(store, task['id']))
    assert database_snapshot(store) == before


def test_restore_rejects_missing_nested_spectrum_before_switch(store, base):
    from production_backup import restore_copy
    from production_paths import default_database
    attach(store, base)
    with store._connection(write=True) as db:
        digest = next(key for key, data in db.execute('SELECT hash,data FROM blobs')
                      if json.loads(zlib.decompress(data)).get('type') == 'Spectrum')
        db.execute('DELETE FROM blobs WHERE hash=?', (digest,))
    with pytest.raises(ValueError, match='缺少'):
        restore_copy(store.path)
    assert not list(default_database().parent.iterdir())
    backup = store.path.with_name('broken-backup.sqlite3')
    with pytest.raises(ValueError, match='缺少'):
        store.backup(backup)
    assert not backup.exists()


def test_import_pending_form_over_clean_copy_of_same_acquisition(store, base, tmp_path):
    from production_migration import preview_record, import_preview
    from session_store import save_session
    task = attach(store, base)
    record = measurement(base)
    commit(store, task['id'], record, {'path': 'saved.csv'})
    path = tmp_path / 'unfinished.json'
    actual = ('100', '', '', '', '')
    save_session(path, dict(inputs={}, batches=(base,), records=(record,),
                            drafts={base.identity: {1: ('unfinished.csv', '2', actual)}}))
    import_preview(store, preview_record(path, store))
    assert store.get_draft(task['id'], 1) == (
        dict(path='unfinished.csv', column='2', actual=list(actual)), True)
    assert store.get_task(task['id'])['resume_required']


def test_restore_rejects_incompatible_table_before_selection(store):
    from production_backup import restore_copy
    from production_paths import default_database
    with store._connection(write=True) as db:
        db.execute('ALTER TABLE tasks RENAME COLUMN selected_group TO lost_group')
    with pytest.raises(ValueError, match='结构'):
        restore_copy(store.path)
    assert not list(default_database().parent.iterdir())


def test_restore_accepts_older_source_index_and_cleans_failed_switch(store, base, tmp_path):
    from production_backup import restore_copy
    task = attach(store, base)
    commit(store, task['id'], measurement(base))
    with store._connection(write=True) as db:
        db.execute('DROP TABLE acquisition_sources')
    folder = tmp_path / 'external-copies'
    with pytest.raises(ValueError, match='本机'):
        restore_copy(store.path, destination_folder=folder)
    assert not list(folder.iterdir())
    restored = restore_copy(store.path, destination_folder=folder, select=False)
    reopened = ProductionStore(restored['path'])
    with reopened._connection() as db:
        assert db.execute('SELECT COUNT(*) FROM acquisition_sources').fetchone()[0] == 1


def test_migration_cannot_append_predecessor_as_latest_acquisition(store, base, tmp_path):
    from production_migration import import_preview, preview_record
    from session_store import save_session
    task = attach(store, base)
    first = measurement(base, created_at='2026-01-01')
    second = replace(first, created_at='2026-01-02')
    commit(store, task['id'], second)
    path = tmp_path / 'earlier-history.json'
    save_session(path, dict(inputs={}, batches=(base,), records=(first, second), drafts={}))
    before = database_snapshot(store)
    preview = preview_record(path, store)
    assert preview['conflicts']
    with pytest.raises(ValueError, match='顺序'):
        import_preview(store, preview)
    assert database_snapshot(store) == before


def test_launcher_self_check_ignores_active_profile(tmp_path, monkeypatch):
    import os
    from production_paths import default_database
    profile = default_database().parent
    profile.mkdir(parents=True)
    pointer = profile / 'active_database.json'
    pointer.write_bytes(b'invalid pointer')
    monkeypatch.delenv('FIVECOLOR_PRODUCTION_DB', raising=False)
    monkeypatch.delenv('FIVECOLOR_DIAGNOSTIC_DIR', raising=False)
    code = """
import sys
import production_self_check
import launch_production
from production_paths import configured_database
def probe(app, folder):
    assert configured_database().is_relative_to(folder)
production_self_check.run = probe
sys.exit(launch_production.main())
"""
    result = subprocess.run([sys.executable, '-B', '-c', code, '--self-check'],
                            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
                            capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert b'PRODUCTION_SELF_CHECK_OK' in result.stdout
    assert list(profile.iterdir()) == [pointer]
    assert pointer.read_bytes() == b'invalid pointer'
    assert list(profile.parent.iterdir()) == [profile]


def test_completed_report_snapshot_is_final_and_does_not_reopen_task(store, ready_task):
    task_id = ready_task['id']
    store.complete(task_id, ready_task['revision'])
    task = store.get_task(task_id)
    report_id, snapshot = store.prepare_report(task_id)
    assert snapshot['final_only'] is True
    assert snapshot['task']['completed_at'] == task['completed_at']
    assert len(snapshot['job']['finals']) == 11
    store.finish_report(report_id, error='synthetic export failure')
    assert store.reports(task_id)[0]['state'] == '失败'
    assert store.reports(task_id)[0]['error'] == 'synthetic export failure'
    assert store.get_task(task_id) == task


def test_backup_is_integral_portable_snapshot_and_can_be_opened(store, base, tmp_path):
    template_id = store.save_template_draft('Backup product', service.template_for(base))
    store.publish_template(template_id)
    task = attach(store, base, template_id=template_id)
    record = measurement(base, 3)
    event_id = commit(store, task['id'], record, {'path': 'saved.csv'})
    store.confirm(task['id'], 3, revision(store, task['id']))
    store.save_draft(task['id'], 1, {'path': 'pending.csv'})
    store.set_preference('synthetic', {'recent': task['id']})
    report_id, report = store.prepare_report(task['id'])
    store.finish_report(report_id, path='archive/report.pdf')
    before = database_snapshot(store)
    destination = tmp_path / 'backups' / 'portable.sqlite3'
    assert store.backup(destination) == destination
    assert database_snapshot(store) == before
    assert [path.name for path in destination.parent.iterdir()] == [destination.name]
    with sqlite3.connect(destination) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert db.execute('PRAGMA user_version').fetchone()[0] == DB_VERSION
        assert db.execute('SELECT id FROM measurements').fetchone()[0] == event_id
        for digest, compressed in db.execute('SELECT hash,data FROM blobs'):
            assert hashlib.sha256(zlib.decompress(compressed)).hexdigest() == digest
    restored = ProductionStore(destination)
    assert database_snapshot(restored) == before
    assert record_signature(restored.get_batch(task['id'])) == record_signature(base)
    assert record_signature(restored.records(task['id'])) == record_signature((record,))
    assert restored.get_draft(task['id'], 1) == ({'path': 'pending.csv'}, True)
    assert restored.job(task['id']) == store.job(task['id'])
    assert restored.preference('synthetic') == {'recent': task['id']}
    assert encode(restored.template(template_id)) == encode(store.template(template_id))
    with restored._connection() as db:
        saved = db.execute('SELECT snapshot FROM reports WHERE id=?', (report_id,)).fetchone()[0]
        assert encode(restored._get(db, saved)) == encode(report)
    commit(store, task['id'], record)
    assert len(restored.records(task['id'])) == 1
    store_after = database_snapshot(store)
    commit(restored, task['id'], measurement(base, 1))
    assert len(restored.records(task['id'])) == 2
    assert database_snapshot(store) == store_after


def test_backup_refuses_overwrite_and_cleans_up_failed_publication(store, base, tmp_path, monkeypatch):
    import production_backup
    attach(store, base)
    existing = tmp_path / 'existing.sqlite3'
    existing.write_bytes(b'do not replace this synthetic file')
    before = database_snapshot(store)
    for destination in (store.path, store.path.parent / '.' / store.path.name, existing):
        with pytest.raises(ValueError, match='不能覆盖'):
            store.backup(destination)
    assert existing.read_bytes() == b'do not replace this synthetic file'
    destination = tmp_path / 'failed-backup' / 'records.sqlite3'
    attempted = []

    def fail_publication(path, target):
        if Path(target) == destination:
            attempted.append(path)
            raise OSError('synthetic backup publication failure')
        pytest.fail('unexpected backup destination')

    monkeypatch.setattr(production_backup, 'publish_copy', fail_publication)
    with pytest.raises(OSError, match='synthetic backup'):
        store.backup(destination)
    assert len(attempted) == 1
    assert not destination.exists() and list(destination.parent.iterdir()) == []
    assert database_snapshot(store) == before


def test_backup_racing_publisher_cannot_overwrite_winner(store, tmp_path, monkeypatch):
    import production_backup
    publish = production_backup.publish_copy
    def competing_copy(temporary, destination):
        destination.write_bytes(b'first copy')
        publish(temporary, destination)
    monkeypatch.setattr(production_backup, 'publish_copy', competing_copy)
    destination = tmp_path / 'copies' / 'backup.sqlite3'
    with pytest.raises(FileExistsError):
        store.backup(destination)
    assert list(destination.parent.iterdir()) == [destination]
    assert destination.read_bytes() == b'first copy'


def test_history_pagination_and_latest_queries_use_indexes_without_spectrum_decoding(
        store, base, monkeypatch):
    task = attach(store, base)
    first = measurement(base, 3)
    commit(store, task['id'], first)
    commit(store, task['id'], replace(first, created_at='2000-01-01T00:00:00'))
    other = attach(store, replace(base, identity='history-other'), device='OTHER')
    commit(store, other['id'], measurement(store.get_batch(other['id']), 3))
    for number in range(7):
        store.create_task(dict(device=f'HISTORY-{number:02d}', product='Searchable'))
    get, connection = store._get, store._connection
    plans, decodes = [], []

    @contextmanager
    def observe(*, write=False):
        with connection(write=write) as db:
            statements = []
            db.set_trace_callback(statements.append)
            yield db
            db.set_trace_callback(None)
            for sql in statements:
                if sql.lstrip().upper().startswith('SELECT') and 'measurements' in sql:
                    plans.append(' '.join(row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + sql)))

    def record_decode(db, digest):
        decodes.append(digest)
        return get(db, digest)

    monkeypatch.setattr(store, '_connection', observe)
    monkeypatch.setattr(store, '_get', record_decode)
    all_rows = store.list_tasks(limit=200)
    pages = [store.list_tasks(limit=3, offset=offset) for offset in range(0, len(all_rows), 3)]
    assert [row['id'] for page in pages for row in page] == [row['id'] for row in all_rows]
    assert len({row['id'] for row in all_rows}) == 9
    assert len(store.list_tasks(search='Searchable', status='准备中')) == 7
    assert {row['id'] for row in store.list_tasks(status='调测中')} == {task['id'], other['id']}
    rows = store.summaries(task['id'], batch=base)
    selection = store.report_selection(task['id'])
    assert len(rows) == 11 and len(selection['records']) == 2
    assert decodes == []
    latest = store.latest_record(task['id'], 3)
    assert latest.created_at == '2000-01-01T00:00:00'
    assert len(decodes) == 1
    assert len(plans) >= 3
    assert all('measurements_group' in plan for plan in plans), plans
    assert all('SCAN measurements' not in plan for plan in plans), plans


def test_prepare_batch_uses_published_legacy_standard_after_original_is_moved(
        store, base, tmp_path):
    standard_path = tmp_path / 'original-standard.csv'
    write_spectrum(standard_path, base.standard)
    standard = service.load_spectrum((str(standard_path), ''))
    template = service.template_for(replace(base, standard=standard))
    template['layout'] = ({'fixed_orange': None}, *template['layout'], {'fixed_orange': None})
    template_id = store.save_template_draft('Portable legacy product', template)
    store.publish_template(template_id)
    standard_path.rename(tmp_path / 'moved-standard.csv')
    assert not standard_path.exists()
    task = store.create_task(dict(device='PORTABLE'), template_id)
    values = dict(
        standard=(str(standard_path), ''),
        calibration={key: (curve.input_file.path, '') for key, curve in base.curves},
        anchor=(write_spectrum(tmp_path / 'anchor.csv', base.anchor_measured), ''),
        actual=list(map(str, ANCHOR)), confirmed=True,
        settings=dict(method='must use the published settings'),
    )
    store.save_preparation(task['id'], values)
    published = store.template(template_id)
    before = encode(published)
    assert published['settings']['method'] == opt.LEGACY
    assert published['standard'].input_file.path == str(standard_path.resolve())
    batch = service.prepare_batch(values, published)
    assert encode(published) == before
    assert record_signature(batch.standard) == record_signature(standard)
    assert batch.anchor_levels == ANCHOR and batch.optimization is None
    assert batch.mode == base.mode and batch.anchor_comparison.alignment_sample == 57
    assert groups.group_ids(batch) == (12, *range(1, 12), 13)
    assert all(Path(source.path).is_file() for source in batch.snapshots)
    assert str(standard_path.resolve()) not in {source.path for source in batch.snapshots}
    store.attach_batch(task['id'], batch, revision(store, task['id']))
    reopened = ProductionStore(store.path)
    assert record_signature(reopened.get_batch(task['id'])) == record_signature(batch)
    record = service.compare_measurement(
        reopened.get_batch(task['id']), 3, dict(path=values['anchor'][0], actual=values['actual']))
    assert record.comparison.overlap == pytest.approx(100)


def test_raw_101_point_report_keeps_saved_comparisons_and_exports_via_service(
        store, curves, tmp_path, monkeypatch):
    batch = make_batch(curves, mode='原始强度')
    task = attach(store, batch)
    # Different intensity makes accidentally normalizing/re-aligning observable.
    measured = replace(batch.anchor_measured, intensities=batch.anchor_measured.intensities * .5)
    path = write_spectrum(tmp_path / 'raw-half.csv', measured)
    values = dict(path=path, actual=list(map(str, ANCHOR)))
    first = service.compare_measurement(batch, 3, values)
    assert first.comparison.overlap == pytest.approx(50)
    assert first.comparison.mode == '原始强度' and first.comparison.alignment_sample is None
    commit(store, task['id'], first, values)
    predicted = groups.get_group(batch, 4).predicted
    assert predicted is not None
    model_values = dict(path=write_spectrum(tmp_path / 'model-half.csv',
                                          replace(predicted, intensities=predicted.intensities * .5)),
                        actual=list(map(str, ANCHOR)))
    model_record = service.compare_measurement(batch, 4, model_values)
    assert model_record.comparison is not None
    assert model_record.comparison.overlap == pytest.approx(50)
    assert '模型' in model_record.comparison.reference_name
    commit(store, task['id'], model_record, model_values)
    _, saved = store.prepare_report(task['id'])
    from group_measurement_report import select_measurements

    def no_recomparison(*args, **kwargs):
        pytest.fail('production reports must use persisted comparisons without forcing sample 299')

    monkeypatch.setattr(gt, 'compare_spectra', no_recomparison)
    rows = {r.number: r for r in select_measurements(
        api, saved['batch'], saved['records'], preserve_saved=True)}
    assert rows[1].measured is None and rows[1].actual == ()
    for number, expected in ((3, first), (4, model_record)):
        row = rows[number]
        assert row.error == '' and row.saved_count == 1
        assert len(row.comparison.wavelengths) == 101
        assert record_signature(row.comparison) == record_signature(expected.comparison)
        np.testing.assert_array_equal(row.comparison.candidate, expected.measured.intensities)
    # Exercise the real report worker, PDF backend and CSV publication headlessly.
    result = queue.Queue()
    service.report_process(tmp_path / 'report', saved['batch'], saved['records'],
                           saved['job'], saved['final_only'], result)
    status, payload = result.get_nowait()
    assert status == 'ok', payload
    output = Path(payload)
    pdf, = output.glob('*.pdf')
    assert pdf.read_bytes().startswith(b'%PDF-')
    table, = output.glob('*.csv')
    with table.open(encoding='utf-8-sig', newline='') as handle:
        exported = {int(row['组']): row for row in csv.DictReader(handle)}
    for number, expected in ((3, first), (4, model_record)):
        assert float(exported[number]['谱形重合%']) == pytest.approx(expected.comparison.overlap)
        assert float(exported[number]['相对RMSE%']) == pytest.approx(expected.comparison.relative_rmse)
        assert exported[number]['对齐点'] == '' and exported[number]['对齐波长nm'] == ''
        assert float(exported[number]['实测对齐增益']) == 1
        assert exported[number]['无法比较原因'] == ''
        assert exported[number]['设备编号'] == task['device']
    assert exported[1]['A实际'] == '' and exported[1]['谱形重合%'] == ''


def test_store_and_service_import_without_gui_or_optional_solver():
    code = """
import importlib.abc
import sys
class NoGUI(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname.split('.')[0] in (
            'tkinter', '_tkinter', 'PySide6', 'PyQt6', 'PyQt5', 'scipy',
            'five_color_reconstruction_tool', 'production_ui'):
            raise AssertionError('unexpected dependency: ' + fullname)
sys.meta_path.insert(0, NoGUI())
import production_store
import production_service
assert production_store.ProductionStore
assert production_service.prepare_batch
"""
    result = subprocess.run([sys.executable, '-B', '-c', code], text=True, capture_output=True,
                            cwd=Path(__file__).resolve().parents[1], timeout=30)
    assert result.returncode == 0, result.stderr
