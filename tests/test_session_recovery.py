"""Persistence boundaries: atomic failure, safe recovery, readonly history and lazy imports."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pytest

import five_color_reconstruction_tool as m
import group_transfer as gt
import session_store as store
from test_group_transfer import setup_curves, make_batch, setup_ui
from test_workbench_ui import workbench
from test_performance_workflow import pump


def example(tmp_path):
    batch = make_batch(setup_curves(tmp_path))
    record = gt.record_measurement(m, batch, 3, batch.anchor_measured, batch.anchor_levels)
    return dict(inputs={}, batches=(batch,), records=(record,), drafts={})


def test_full_snapshot_roundtrip_after_original_files_disappear(tmp_path):
    state = example(tmp_path)
    path = tmp_path/'session.json'
    store.save_session(path, state)
    original = state['batches'][0]
    for snap in original.snapshots:
        Path(snap.path).unlink()
    restored = store.load_session(path, m)
    batch = restored['batches'][0]
    assert batch.identity == original.identity
    assert len(batch.groups) == 11 and len(restored['records']) == 1
    assert batch.anchor_levels == original.anchor_levels
    for a, b in zip(batch.groups, original.groups):
        assert a.channels == b.channels
        if a.predicted is not None:
            np.testing.assert_array_equal(a.predicted.intensities, b.predicted.intensities)
            assert not a.predicted.intensities.flags.writeable
    for (_, a), (_, b) in zip(batch.curves, original.curves):
        assert a.column_levels == b.column_levels and len(a.spectra) == 11
        np.testing.assert_array_equal(a.spectra[0].intensities, b.spectra[0].intensities)


def test_atomic_failure_keeps_previous_complete_session(tmp_path, monkeypatch):
    state = example(tmp_path)
    path = tmp_path/'session.json'
    store.save_session(path, state)
    previous = path.read_bytes()
    def denied(*a):
        raise PermissionError('locked')
    monkeypatch.setattr(store.os, 'replace', denied)
    with pytest.raises(PermissionError):
        store.save_session(path, dict(state, records=()))
    assert path.read_bytes() == previous
    assert not list(tmp_path.glob('.saving_*.tmp'))


@pytest.mark.parametrize('mutation', ['schema', 'digest', 'type', 'truncated'])
def test_corrupt_or_incompatible_session_rejected_without_rewriting(tmp_path, mutation):
    path = tmp_path/'session.json'
    store.save_session(path, example(tmp_path))
    doc = json.loads(path.read_text(encoding='utf-8'))
    if mutation == 'schema':
        doc['schema'] = 999
    elif mutation == 'digest':
        doc['sha256'] = '0'*64
    elif mutation == 'type':
        doc['payload'] = {'type': 'exec', 'fields': {}}
        import hashlib
        doc['sha256'] = hashlib.sha256(store._json(doc['payload']).encode('utf-8')).hexdigest()
    path.write_text(json.dumps(doc) if mutation != 'truncated' else '{"schema":', encoding='utf-8')
    previous = path.read_bytes()
    with pytest.raises(ValueError):
        store.load_session(path, m)
    assert path.read_bytes() == previous


def test_ui_autosave_restore_drafts_and_readonly_history(workbench, tmp_path):
    app = workbench
    setup_ui(app, tmp_path)
    app.transfer_actual_levels['orange'].set('123')
    app.transfer_measurement_path.set('unfinished.csv')
    app._save_session_now()
    pump(app, lambda: not app._session_writing)
    saved = app._session_path
    assert saved.is_file(), app._session_error
    batch = app.transfer_batch
    # Simulate another launch without destroying the shared fixture's root.
    app.transfer_batch = None
    app.transfer_batches = []
    app.transfer_records = []
    app._transfer_batch_drafts = {}
    app._session_path = tmp_path/'sessions'/'another-instance.json'
    assert app._restore_session(saved)
    pump(app, lambda: not app._busy)
    assert not app._test_dialogs
    assert app.transfer_batch.identity == batch.identity
    assert app._transfer_historical and not app.transfer_confirm.get()
    assert app.transfer_record_button.instate(['disabled'])
    assert app.transfer_copy_button.instate(['disabled'])
    assert app.transfer_actual_levels['orange'].get() == '123'
    assert app.transfer_measurement_path.get() == 'unfinished.csv'
    assert not app._record_transfer_measurement()
    assert app.reconstruction is None
    app._show_session_center()
    assert not app.session_export_buttons[2].instate(['disabled'])
    assert app.session_export_buttons[0].instate(['disabled'])
    pump(app, lambda: not app._session_writing)
    assert store.load_session(saved, m)['batches'][0].identity == batch.identity


def test_passive_group_navigation_does_not_read_source_files(workbench, tmp_path, monkeypatch):
    app = workbench
    setup_ui(app, tmp_path)
    calls = []
    monkeypatch.setattr('group_transfer_ui.verify_snapshots', lambda *a: calls.append(a))
    for group in ('1', '2', '3', '4', '5'):
        app.transfer_tree.selection_set(group)
        app._select_transfer_group()
    assert not calls
    app._copy_transfer_levels()
    assert calls  # Executable suggestions still cross the freshness boundary.


def test_startup_import_does_not_require_scipy(tmp_path):
    script = r'''
import sys, importlib.abc
class NoScipy(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname == 'scipy' or fullname.startswith('scipy.'):
            raise ImportError('test: scipy unavailable')
sys.meta_path.insert(0, NoScipy())
import five_color_reconstruction_tool as m
import workbench_ui
from pathlib import Path
workbench_ui.preference_path = lambda: Path(sys.argv[1])/'preferences.json'
root = m.tk.Tk()
root.withdraw()
app = m.FiveColorReconstructionApp(root)
assert 'scipy.optimize' not in sys.modules
try:
    m.lsq_linear([[1.]], [1.])
except RuntimeError as exc:
    assert '检查程序包' in str(exc)
else:
    raise AssertionError('dependency failure was hidden')
root.destroy()
print('LAZY_BACKEND_OK')
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path)],
                            capture_output=True, text=True, encoding='utf-8', timeout=40,
                            env=dict(os.environ, PYTHONIOENCODING='utf-8'))
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'LAZY_BACKEND_OK' in result.stdout


def test_recover_newer_copy_merges_measurements_without_duplicates(tmp_path):
    state = example(tmp_path)
    one = state['records'][0]
    two = replace(one, created_at='2026-09-21T12:34:56', note='second measurement')
    assert store.additional_records((one,), (one, two)) == (two,)
    assert store.additional_records((one, two), (one, two)) == ()
    # Two identical measurements are still two acquisition records.
    assert store.additional_records((one,), (one, one)) == (one,)


def test_autosave_failure_on_close_keeps_window_open(workbench, tmp_path, monkeypatch):
    app = workbench
    setup_ui(app, tmp_path)
    if app._session_writing:
        pump(app, lambda: not app._session_writing)
    requests = []
    destroyed = []
    def denied(*a):
        raise PermissionError('disk full')
    monkeypatch.setattr('session_ui.save_session', denied)
    monkeypatch.setattr('session_ui.messagebox.askyesno', lambda *a, **kw: requests.append(a) or False)
    with monkeypatch.context() as patch:
        patch.setattr(app.root, 'destroy', lambda: destroyed.append(True))
        app.transfer_anchor_levels['orange'].set('777')
        app._close_with_transfer_records()
        pump(app, lambda: not app._session_writing)
        assert requests and not destroyed
    assert not app._session_close_requested and 'disk full' in app._session_error
    assert '失败' in app.session_button.cget('text')
