"""Standard-library-only version, provenance and exception reporting helpers."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

APP_VERSION = '2026.12.01.2-RC34'
BUILD_LABEL = '生产工作台候选版'


def application_directory() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(relative: str) -> Path:
    """Bundled resources are resolved from _MEIPASS, not the caller's CWD."""
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    return base / relative


@dataclass(frozen=True)
class FileSnapshot:
    path: str
    sha256: str


def file_snapshot(path: str | Path, raw: bytes | None = None) -> FileSnapshot:
    resolved = Path(path).resolve()
    return FileSnapshot(
        str(resolved), hashlib.sha256(resolved.read_bytes() if raw is None else raw).hexdigest())


def verify_snapshots(snapshots) -> None:
    # The same target is shared by reconstruction and validation; hash once per check.
    # Different digests for the same path remain distinct and must still fail.
    for item in dict.fromkeys(snapshots):
        try:
            current = file_snapshot(item.path)
        except OSError as exc:
            raise ValueError(f'输入文件无法读取，请重新计算：{item.path}') from exc
        if current != item:
            raise ValueError(f'输入文件内容已改变，请重新计算：{item.path}')


def build_information() -> dict:
    manifest = application_directory() / 'build_info.json'
    if getattr(sys, 'frozen', False) and manifest.is_file():
        try:
            information = json.loads(manifest.read_text(encoding='utf-8'))
            if information.get('app_version') != APP_VERSION:
                raise RuntimeError('程序与 build_info.json 的版本不一致，请重新解压完整包。')
            return information
        except (OSError, ValueError):
            pass
    sources = {}
    for name in ('spectral_core.py', 'runtime_support.py',
                 'spectral_colorimetry.py', 'launch_production.py'):
        path = Path(__file__).resolve().parent / name
        if path.is_file():
            sources[name] = file_snapshot(path).sha256
    return {'app_version': APP_VERSION, 'build_label': BUILD_LABEL,
            'python': sys.version.split()[0], 'source_sha256': sources}


def log_exception(context: str, exc_info=None) -> Path | None:
    """Try the application folder, then per-user logs and TEMP when read-only."""
    exc_info = sys.exc_info() if exc_info is None else exc_info
    text = (
        f'\n[{datetime.now().isoformat(timespec="seconds")}] {APP_VERSION} {context}\n'
        + ''.join(traceback.format_exception(*exc_info)))
    candidates = [
        application_directory(),
        Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'FiveColorTool' / 'logs',
        Path(tempfile.gettempdir()) / 'FiveColorTool' / 'logs',
    ]
    # Build/self-check diagnostics must not ship as apparent customer failures.
    if os.environ.get('FIVECOLOR_DIAGNOSTIC_DIR'):
        candidates.insert(0, Path(os.environ['FIVECOLOR_DIAGNOSTIC_DIR']))
    for folder in candidates:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / 'startup_error.log'
            with path.open('a', encoding='utf-8') as handle:
                handle.write(text)
            return path
        except OSError:
            continue
    return None


def report_fatal_error(context: str, exc_info=None) -> None:
    path = log_exception(context, exc_info)
    message = f'{context}。\n' + (f'错误日志：{path}' if path else '错误日志无法写入。')
    if '--self-check' not in sys.argv:
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            try:
                messagebox.showerror('五色光源工具启动失败', message, parent=root)
            finally:
                root.destroy()
        except Exception:
            pass
    if sys.stderr is not None:
        sys.stderr.write(message + '\n')
