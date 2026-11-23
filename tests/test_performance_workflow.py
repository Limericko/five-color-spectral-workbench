"""Responsiveness and stale-result isolation without fragile speed assertions."""
import threading
import time

import numpy as np
import pytest

import background_workflow as background
import five_color_reconstruction_tool as m
from test_workbench_ui import workbench


def pump(app, predicate, timeout=10):
    deadline = time.perf_counter() + timeout
    while not predicate():
        app.root.update()
        if time.perf_counter() > deadline:
            raise AssertionError('background operation timed out')
        time.sleep(.005)
    app.root.update()


def test_background_solve_rejects_changed_then_restored_configuration(workbench, monkeypatch):
    app = workbench
    started, release = threading.Event(), threading.Event()
    compute = background.compute_configuration
    main_thread = threading.get_ident()
    worker_threads = []
    def controlled(api, configuration):
        worker_threads.append(threading.get_ident())
        started.set()
        assert release.wait(5)
        return compute(api, configuration)
    monkeypatch.setattr(background, 'compute_configuration', controlled)
    try:
        assert app._solve_async()
        pump(app, started.is_set)
        assert app._busy and app.solve_button.instate(['disabled'])
        assert not app._solve_async()
        callback = []
        app.root.after(0, lambda: callback.append(True))
        app.root.update()
        assert callback and worker_threads == [worker_threads[0]]
        assert worker_threads[0] != main_thread
        original = app.target_path.get()
        app.target_path.set('other.csv')
        app.target_path.set(original)
    finally:
        release.set()
        pump(app, lambda: not app._busy)
    assert app.reconstruction is None
    assert '丢弃' in app.status_text.get()
    assert not app.solve_button.instate(['disabled'])


def test_background_success_matches_synchronous_results_and_ui_thread(workbench, monkeypatch):
    app = workbench
    reference = app.reconstruction.coefficients.copy()
    accepted = []
    accept = app._accept_solve
    main_thread = threading.get_ident()
    def on_main(*args):
        accepted.append(threading.get_ident())
        return accept(*args)
    monkeypatch.setattr(app, '_accept_solve', on_main)
    app.solve_button.invoke()
    pump(app, lambda: not app._busy)
    np.testing.assert_allclose(app.reconstruction.coefficients, reference)
    assert accepted == [main_thread]
    app.measured_path.set(app.target_path.get())
    for variable in app.actual_level_vars.values():
        variable.set('2000')
    app.validate_button.invoke()
    pump(app, lambda: not app._busy)
    assert app.validation is not None and app.validation.metrics.rmse == 0
    app._show_prediction()
    app.prediction_allow_linear.set(True)
    app.prediction_run_button.invoke()
    pump(app, lambda: not app._busy)
    assert app.prediction is not None
    assert all(c.current == c.suggested == 2000 for c in app.prediction.channels)
    assert app._test_dialogs == []


def test_background_validation_rejects_edit_during_first_measurement(workbench, monkeypatch):
    app = workbench
    app.measured_path.set(app.target_path.get())
    started, release = threading.Event(), threading.Event()
    validate = m.validate_measured_spectrum
    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return validate(*args, **kwargs)
    monkeypatch.setattr(m, 'validate_measured_spectrum', delayed)
    try:
        assert app._validate_async()
        pump(app, started.is_set)
        app.actual_level_vars['red'].set('3000')
    finally:
        release.set()
        pump(app, lambda: not app._busy)
    assert app.validation is None
    assert app.actual_level_vars['red'].get() == '3000'
    assert '丢弃' in app.status_text.get()


def test_background_prediction_rejects_option_changes(workbench, monkeypatch):
    app = workbench
    app.measured_path.set(app.target_path.get())
    for var in app.actual_level_vars.values():
        var.set('2000')
    app._validate()
    app._show_prediction()
    app.prediction_allow_linear.set(True)
    started, release = threading.Event(), threading.Event()
    predict = m.predict_next_levels
    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return predict(*args, **kwargs)
    monkeypatch.setattr(m, 'predict_next_levels', delayed)
    try:
        app.prediction_run_button.invoke()
        pump(app, started.is_set)
        app.prediction_step.set('10')
    finally:
        release.set()
        pump(app, lambda: not app._busy)
    assert app.prediction is None
    assert app.prediction_export_button.instate(['disabled'])


def test_background_detects_file_changed_without_path_change(workbench):
    app = workbench
    from pathlib import Path
    app.measured_path.set(app.target_path.get())
    path = Path(app.target_path.get())
    path.write_bytes(path.read_bytes() + b'\nchanged\n')
    assert app._validate_async()
    pump(app, lambda: not app._busy)
    assert app.reconstruction is None and app.validation is None
    assert any('改变' in str(dialog) for dialog in app._test_dialogs)


def test_background_failure_restores_controls(workbench, monkeypatch):
    app = workbench
    def fail(*_):
        raise ValueError('模拟读文件失败')
    monkeypatch.setattr(background, 'compute_configuration', fail)
    app.solve_button.invoke()
    pump(app, lambda: not app._busy)
    assert app.reconstruction is None
    assert not app.solve_button.instate(['disabled'])
    assert '模拟读文件失败' in app.status_text.get()


def test_close_while_worker_runs_never_calls_tk_from_worker(workbench, monkeypatch):
    app = workbench
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    def slow(*_):
        started.set()
        release.wait(5)
        finished.set()
        return None
    monkeypatch.setattr(background, 'compute_configuration', slow)
    try:
        assert app._solve_async()
        pump(app, started.is_set)
        # Same disposal path as root's Destroy event, without destroying fixture root twice.
        app._background_destroyed(type('Event', (), {'widget': app.root})())
        assert app._closing and app._background_poll is None
    finally:
        release.set()
        assert finished.wait(5)
    app.root.update()
    assert app.reconstruction is None


def test_repeated_refresh_and_edits_reuse_artists_and_skip_hidden_canvas(workbench, monkeypatch):
    app = workbench
    app.measured_path.set(app.target_path.get())
    app._validate()
    lines = tuple(app.ax_spectrum.lines)
    source_lines = tuple(app.ax_sources.lines)
    rows = app.metric_tree.get_children()
    draws = []
    monkeypatch.setattr(app.source_canvas, 'draw', lambda: draws.append(True))
    def no_clear(*_):
        raise AssertionError('axis rebuilt during normal interaction')
    for axis in (app.ax_spectrum, app.ax_residual, app.ax_sources):
        monkeypatch.setattr(axis, 'clear', no_clear)
    app._refresh_workflow()
    assert app.metric_tree.get_children() == rows
    app.actual_level_vars['red'].set('20')
    assert tuple(app.ax_spectrum.lines) == lines
    assert tuple(app.ax_sources.lines) == source_lines
    assert not app._spectrum_presenter.main[2].get_visible()
    app._toggle_theme(persist=False)
    app.root.update()
    assert not draws
    app._validate()
    assert app._spectrum_presenter.main[2].get_visible()
    np.testing.assert_array_equal(app._spectrum_presenter.main[2].get_ydata(), app.validation.measured)


def test_closing_settings_releases_wheel_callbacks_and_canvas_references(workbench):
    app = workbench
    baseline_tags = set(app._wheel_tags)
    baseline_canvases = len(app._plain_canvases)
    for _ in range(4):
        app._show_settings()
        new_tags = set(app._wheel_tags) - baseline_tags
        assert new_tags
        app._cancel_settings()
        assert set(app._wheel_tags) == baseline_tags
        assert len(app._plain_canvases) == baseline_canvases
        for tag in new_tags:
            assert not app.root.bind_class(tag, '<MouseWheel>')


def test_duplicate_snapshot_hashing_keeps_conflict_detection(tmp_path, monkeypatch):
    import runtime_support as runtime
    path = tmp_path / 'input.csv'
    path.write_text('same file', encoding='utf-8')
    snapshot = runtime.file_snapshot(path)
    calls = []
    original = runtime.file_snapshot
    def counted(*args):
        calls.append(args)
        return original(*args)
    monkeypatch.setattr(runtime, 'file_snapshot', counted)
    runtime.verify_snapshots((snapshot, snapshot, snapshot))
    assert len(calls) == 1
    with pytest.raises(ValueError, match='改变'):
        runtime.verify_snapshots((snapshot, runtime.FileSnapshot(snapshot.path, 'different')))
