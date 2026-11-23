"""Concrete second-review scenarios at persistence and migration boundaries."""
from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spectral_core as api
import group_transfer as gt
from runtime_support import FileSnapshot
from production_store import ProductionStore
from production_self_check import synthetic_batch
from production_migration import preview_record, import_preview
from session_store import save_session


def setup(tmp_path):
    store = ProductionStore(tmp_path / 'records.sqlite3')
    batch = synthetic_batch()
    task = store.create_task(dict(device='SN'))
    store.attach_batch(task['id'], batch, task['revision'])
    return store, store.get_task(task['id']), batch


def record(batch, levels=None):
    return gt.record_measurement(api, batch, 1, batch.anchor_measured,
                                 levels or batch.anchor_levels, use_saved_reference=True)


def draft(value):
    return dict(path=value.measured.input_file.path if value.measured.input_file else '',
                column=dict(value.measured.metadata).get('选择的强度列', ''),
                actual=list(map(str, value.actual_levels)))


def test_import_new_record_replaces_clean_snapshot_but_preserves_dirty_draft(tmp_path):
    store, task, batch = setup(tmp_path)
    a = record(batch)
    store.commit_measurement(task['id'], a, task['revision'], draft(a))
    b = record(batch, (100, 200, 300, 400, 500))
    path = tmp_path / 'later.json'
    save_session(path, dict(inputs={}, batches=(batch,), records=(a, b), drafts={}))
    import_preview(store, preview_record(path, store))
    assert store.get_draft(task['id'], 1) == (draft(b), False)
    assert store.latest_record(task['id'], 1).actual_levels == b.actual_levels
    local = dict(path='unfinished.csv', column='', actual=['0', '', '', '', ''])
    store.save_draft(task['id'], 1, local)
    c = record(batch, (200, 300, 400, 500, 600))
    path2 = tmp_path / 'later2.json'
    save_session(path2, dict(inputs={}, batches=(batch,), records=(a, b, c), drafts={}))
    import_preview(store, preview_record(path2, store))
    assert store.get_draft(task['id'], 1) == (local, True)


def test_confirmation_binds_event_identity_even_for_equal_signature(tmp_path):
    store, task, batch = setup(tmp_path)
    a = record(batch)
    event1 = store.commit_measurement(task['id'], a, task['revision'], draft(a))
    event2 = store.commit_measurement(task['id'], a, store.get_task(task['id'])['revision'], draft(a))
    assert event1 != event2
    with pytest.raises(ValueError, match='重新查看'):
        store.confirm(task['id'], 1, store.get_task(task['id'])['revision'], expected_token=event1)
    assert not store.job(task['id'])['finals']
    store.confirm(task['id'], 1, store.get_task(task['id'])['revision'], expected_token=event2)
    assert '1' in store.job(task['id'])['finals']


def test_duplicate_source_detected_across_groups_and_intervening_measurements(tmp_path):
    store, task, batch = setup(tmp_path)
    a = replace(record(batch), measured=replace(batch.anchor_measured, input_file=FileSnapshot('a.csv', 'a' * 64)))
    b = replace(record(batch), measured=replace(batch.anchor_measured, input_file=FileSnapshot('b.csv', 'b' * 64)))
    for item in (a, b):
        store.commit_measurement(task['id'], item, store.get_task(task['id'])['revision'], draft(item))
    assert store.duplicate_source(task['id'], a)
    assert store.duplicate_source(task['id'], replace(a, group_number=2))
    other_column = replace(a, measured=replace(a.measured, metadata=(('选择的强度列', '2'),)))
    assert not store.duplicate_source(task['id'], other_column)


def test_binding_imported_device_reallocates_round_number(tmp_path):
    store, existing, batch = setup(tmp_path)
    anonymous = []
    for _ in range(2):
        task = store.create_task(dict(device='未绑定设备'))
        store.acknowledge_resume(task['id'], 'SN')
        anonymous.append(store.get_task(task['id']))
    assert [existing['run_number'], *(item['run_number'] for item in anonymous)] == [1, 2, 3]


def test_existing_database_backfills_source_index(tmp_path):
    store, task, batch = setup(tmp_path)
    a = replace(record(batch), measured=replace(batch.anchor_measured, input_file=FileSnapshot('a.csv', 'a' * 64)))
    store.commit_measurement(task['id'], a, task['revision'], draft(a))
    with store._connection(write=True) as db:
        db.execute('DROP TABLE acquisition_sources')
    reopened = ProductionStore(store.path)
    assert reopened.duplicate_source(task['id'], a)
    assert len(reopened.records(task['id'])) == 1
