"""Copy the actual candidate to a fresh Chinese path and launch without development PATH."""
import ctypes
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


def close_own_window(pid):
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_ssize_t)
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    @callback_type
    def callback(hwnd, _):
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)
        return True
    user32.EnumWindows(callback, 0)


def main():
    package = Path(sys.argv[1]).resolve()
    manifest = json.loads((package / 'package_manifest.json').read_text(encoding='utf-8'))
    for name, digest in manifest['files'].items():
        with (package / name).open('rb') as handle:
            assert hashlib.file_digest(handle, 'sha256').hexdigest() == digest, name
    results = dict(package=str(package), files_checked=len(manifest['files']),
                   scope='fresh copied path and sanitized runtime env on same Windows host, not a separate computer')
    with tempfile.TemporaryDirectory(prefix='五色 候选验收_') as temporary:
        folder = Path(temporary)
        copy = folder / '中文 完整程序'
        shutil.copytree(package, copy)
        env = dict(os.environ)
        for key in ('PYTHONPATH', 'PYTHONHOME', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH',
                    'QT_SCALE_FACTOR', 'MPLBACKEND', 'MPLCONFIGDIR'):
            env.pop(key, None)
        windows = os.environ['SystemRoot']
        env['PATH'] = ';'.join((os.path.join(windows, 'System32'),
                               os.path.join(windows, 'System32/WindowsPowerShell/v1.0'), windows))
        env['LOCALAPPDATA'] = str(folder / 'local')
        env['FIVECOLOR_DIAGNOSTIC_DIR'] = str(folder / 'logs')
        env['FIVECOLOR_PRODUCTION_DB'] = str(folder / 'records.sqlite3')
        hidden = subprocess.STARTUPINFO()
        hidden.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        hidden.wShowWindow = 0
        exe = copy / '五色光源生产工作台.exe'
        start = time.perf_counter()
        completed = subprocess.run([str(exe), '--self-check'], cwd=copy, env=env,
                                   startupinfo=hidden, timeout=150, capture_output=True)
        assert completed.returncode == 0, completed.stderr
        assert (copy / 'production_self_check_result.txt').read_text(encoding='utf-8').startswith(
            'PRODUCTION_SELF_CHECK_OK')
        results['copied_selfcheck_seconds'] = time.perf_counter() - start
        launches = []
        for index in range(2):
            before = set((folder / 'logs').glob('runtime_*.log'))
            start = time.perf_counter()
            process = subprocess.Popen([str(exe)], cwd=copy, env=env, startupinfo=hidden)
            try:
                ready = None
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    assert process.poll() is None, 'GUI exited before ready'
                    for file in set((folder / 'logs').glob('runtime_*.log')) - before:
                        for line in file.read_text(encoding='utf-8').splitlines():
                            try:
                                event = json.loads(line)
                            except ValueError:
                                continue
                            if event.get('event') == 'qt_window_ready':
                                ready = (time.perf_counter() - start, event)
                    if ready:
                        break
                    time.sleep(.05)
                assert ready is not None, 'GUI startup timed out'
                time.sleep(.3)
                close_own_window(process.pid)
                result = process.wait(timeout=25)
                assert result == 0, result
                launches.append(dict(elapsed_to_ready_seconds=ready[0],
                                     runtime_elapsed_seconds=ready[1]['elapsed_s'], exit_code=result))
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
        results['launches'] = launches
        logs = []
        for file in (folder / 'logs').glob('runtime_*.log'):
            text = file.read_text(encoding='utf-8')
            assert '"event": "exception"' not in text, file.name
            logs.append(text)
        evidence = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else Path(__file__).parent / 'evidence'
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / 'copied_package_runtime_logs.txt').write_text('\n'.join(logs), encoding='utf-8')
    (evidence / 'copied_package_check.json').write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(results, ensure_ascii=False))


if __name__ == '__main__':
    main()
