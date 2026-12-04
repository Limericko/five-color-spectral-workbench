"""Failure diagnostics, cache isolation, copied-package validation and startup exit."""
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest
import package_integrity as integrity
import runtime_diagnostics as diagnostics
import startup_window


def test_plot_cache_reused_but_isolated_after_move(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setattr(diagnostics, 'application_directory', lambda: tmp_path/'package_a')
    first = diagnostics.configure_plot_cache()
    (first/'cached_fontlist').write_text('keep', encoding='utf-8')
    monkeypatch.setenv('MPLCONFIGDIR', str(tmp_path/'pyinstaller_temporary'))
    assert diagnostics.configure_plot_cache() == first
    assert (first/'cached_fontlist').read_text() == 'keep'
    monkeypatch.setattr(diagnostics, 'application_directory', lambda: tmp_path/'package_b')
    second = diagnostics.configure_plot_cache()
    assert second != first and Path(os.environ['MPLCONFIGDIR']) == second


def test_unwritable_cache_preserves_temporary_fallback(tmp_path, monkeypatch):
    occupied = tmp_path/'occupied'
    occupied.write_text('not a directory')
    monkeypatch.setenv('LOCALAPPDATA', str(occupied))
    monkeypatch.setenv('MPLCONFIGDIR', str(tmp_path/'fallback'))
    assert diagnostics.configure_plot_cache() is None
    assert os.environ['MPLCONFIGDIR'] == str(tmp_path/'fallback')


def test_session_fault_handle_lifetime_exception_and_final_reason(tmp_path, monkeypatch):
    monkeypatch.setenv('FIVECOLOR_DIAGNOSTIC_DIR', str(tmp_path))
    captured = []
    monkeypatch.setattr(diagnostics.faulthandler, 'enable', lambda **kw: captured.append(kw))
    session = diagnostics.RuntimeSession()
    try:
        raise OSError(22, 'Invalid argument', 'example.exe')
    except OSError:
        session.exception('import failure', sys.exc_info())
    session.finish('startup_failed')
    session.finish('must not overwrite the reason')
    text = session.path.read_text(encoding='utf-8')
    events = [json.loads(line) for line in text.splitlines() if line.startswith('{')]
    assert events[0]['event'] == 'process_start'
    assert events[-1]['reason'] == 'startup_failed'
    assert sum(e['event'] == 'process_end' for e in events) == 1
    assert 'OSError: [Errno 22]' in text
    assert captured[0]['file'] is session.handle and not session.handle.closed
    session.handle.close()  # handler was mocked; no native fault handler owns it


@pytest.mark.skipif(os.name != 'nt', reason='Windows independent distribution checker')
def test_distribution_checks_full_copy_missing_and_corrupt_files(tmp_path):
    package = tmp_path/'中文 程序包'
    (package/'_internal').mkdir(parents=True)
    (package/'五色光源重建工具.exe').write_bytes(b'fixture-executable')
    (package/'五色光源重建工具.pkg').write_bytes(b'fixture-archive')
    dependency = package/'_internal/library.dll'
    dependency.write_bytes(b'fixture-dependency')
    archive = integrity.write_distribution(package, 'test-version')
    assert archive.name == f'{package.name}_test-version_完整包.zip'
    with zipfile.ZipFile(archive) as zipped:
        assert zipped.testzip() is None
        assert package.name + '/五色光源重建工具.pkg' in zipped.namelist()
        assert all(not name.endswith('.log') for name in zipped.namelist())
    def check():
        # Fixed command text, with controlled test directory as cwd.
        return subprocess.run(['cmd.exe', '/d', '/c', '检查程序包.cmd', '--no-pause'],
                              cwd=package, capture_output=True, timeout=30)
    assert check().returncode == 0
    assert 'PACKAGE_OK' in (package/'package_check.txt').read_text(encoding='utf-8-sig')
    dependency.unlink()
    assert check().returncode == 1
    text = (package/'package_check.txt').read_text(encoding='utf-8-sig')
    assert 'PACKAGE_FAILED' in text and 'library.dll' in text
    dependency.write_bytes(b'changed')
    assert check().returncode == 1
    assert 'SHA256 mismatch' in (package/'package_check.txt').read_text(encoding='utf-8-sig')


class FakeSession:
    def __init__(self):
        self.events = []
        self.errors = []
    def event(self, name, **details):
        self.events.append((name, details))
    def exception(self, context, info):
        self.errors.append((context, info))
    def finish(self, reason):
        self.reason = reason


@pytest.mark.parametrize('error', [OSError(22, 'Invalid argument'), SystemExit('archive removed')])
def test_startup_import_failure_and_systemexit_never_fail_silently(monkeypatch, error):
    session = FakeSession()
    errors = []
    def fail(name):
        raise error
    monkeypatch.setattr(startup_window.importlib, 'import_module', fail)
    monkeypatch.setattr(startup_window, 'report_fatal_error', lambda *a: errors.append(a))
    assert startup_window.run_desktop(session) == 1
    assert session.reason == 'startup_failed' and session.errors and errors
    assert any(event[0] == 'startup_window_created' for event in session.events)


def test_release_version_single_source_and_distribution_name(tmp_path):
    import build_production_release as build
    import qt_workbench
    import runtime_support as runtime

    assert build.VERSION == runtime.APP_VERSION
    assert qt_workbench.VERSION == runtime.APP_VERSION

    package = tmp_path / '五色光源生产工作台'
    package.mkdir()
    (package / '五色光源生产工作台.exe').write_bytes(b'fixture-executable')
    archive = integrity.write_distribution(package, runtime.APP_VERSION)
    assert archive.name == f'{package.name}_{runtime.APP_VERSION}_完整包.zip'


def test_user_can_close_startup_before_heavy_imports(monkeypatch):
    import tkinter as tk
    session = FakeSession()
    def event(name, **details):
        if name == 'startup_window_created':
            root = tk._default_root
            root.after(1, lambda: root.tk.call(root.protocol('WM_DELETE_WINDOW')))
    session.event = event
    imports = []
    monkeypatch.setattr(startup_window.importlib, 'import_module', lambda name: imports.append(name))
    assert startup_window.run_desktop(session) == 0
    assert session.reason == 'user_closed'
    assert not imports
