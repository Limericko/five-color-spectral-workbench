"""Small, best-effort process diagnostics; no scientific or GUI imports."""
from __future__ import annotations

import faulthandler
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from datetime import datetime

from runtime_support import APP_VERSION, application_directory, log_exception

_active = None


def configure_plot_cache():
    """Override PyInstaller's per-run temporary MPL cache before any MPL import.

    This onedir package has stable font paths. Isolate by version AND bundle path
    so copying/upgrading cannot reuse cached paths into the previous package.
    The temporary hook directory remains owned/cleaned by PyInstaller.
    """
    location = str(Path(getattr(sys, '_MEIPASS', application_directory())).resolve())
    key = hashlib.sha256(location.encode('utf-8')).hexdigest()[:16]
    base = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'FiveColorTool'
    folder = base / 'cache' / f'mpl-{APP_VERSION}-{key}'
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # Test writes without replacing another instance's probe.
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError:
        # Matplotlib/PyInstaller retains its temporary-directory fallback.
        return None
    os.environ['MPLCONFIGDIR'] = str(folder)
    return folder


class RuntimeSession:
    def __init__(self):
        self.started = time.perf_counter()
        self.handle = None
        self.path = None
        self.finished = False
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        candidates = [
            application_directory() / 'logs',
            Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'FiveColorTool' / 'logs',
            Path(tempfile.gettempdir()) / 'FiveColorTool' / 'logs',
        ]
        if os.environ.get('FIVECOLOR_DIAGNOSTIC_DIR'):
            candidates.insert(0, Path(os.environ['FIVECOLOR_DIAGNOSTIC_DIR']))
        for folder in candidates:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f'runtime_{stamp}_{os.getpid()}.log'
                self.handle = path.open('a', encoding='utf-8', buffering=1)
                self.path = path
                break
            except OSError:
                continue
        self.event('process_start', executable=sys.executable, pid=os.getpid(), parent_pid=os.getppid(),
                   python=sys.version, frozen=bool(getattr(sys, 'frozen', False)),
                   windows=str(sys.getwindowsversion()) if sys.platform == 'win32' else sys.platform,
                   package=str(application_directory()), mode='self_check' if '--self-check' in sys.argv else 'gui',
                   plot_cache=os.environ.get('MPLCONFIGDIR', ''))
        if self.handle is not None:
            try:
                # The retained handle is deliberately not closed before interpreter
                # shutdown: native crashes can also occur during finalization.
                faulthandler.enable(file=self.handle, all_threads=True)
            except (OSError, RuntimeError):
                self.event('native_fault_handler_unavailable')

    def event(self, event, **details):
        if self.handle is None:
            return
        try:
            self.handle.write(json.dumps(dict(
                time=datetime.now().isoformat(timespec='milliseconds'),
                elapsed_s=round(time.perf_counter()-self.started, 3),
                version=APP_VERSION, event=event, **details), ensure_ascii=False) + '\n')
            self.handle.flush()
        except (OSError, ValueError):
            pass

    def exception(self, context, exc_info):
        self.event('exception', context=context, type=exc_info[0].__name__, message=str(exc_info[1]))
        if self.handle is not None:
            try:
                import traceback
                traceback.print_exception(*exc_info, file=self.handle)
                self.handle.flush()
            except (OSError, ValueError):
                pass
        log_exception(context, exc_info)

    def finish(self, reason):
        if not self.finished:
            self.finished = True
            self.event('process_end', reason=reason)


def start_session():
    global _active
    _active = RuntimeSession()
    import threading
    previous = threading.excepthook
    def thread_error(args):
        _active.exception(f'后台线程退出：{args.thread.name}',
                          (args.exc_type, args.exc_value, args.exc_traceback))
        previous(args)
    threading.excepthook = thread_error
    return _active


def runtime_event(event, **details):
    if _active is not None:
        _active.event(event, **details)
