"""Build an isolated, versioned Windows package and verify the packaged executable.

Run with Python 3.13: py -3.13 build_release.py
Existing environments, releases and executables are never replaced.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from runtime_support import APP_VERSION, BUILD_LABEL

ROOT = Path(__file__).resolve().parent


def run(command, log, env=None, **kwargs):
    completed = subprocess.run(
        command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
        env=env, check=False, **kwargs)
    log.flush()
    if completed.returncode:
        raise RuntimeError(f'Command failed ({completed.returncode}); see {log.name}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--skip-install', action='store_true',
                        help='Reuse the existing dedicated environment after version verification.')
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 13):
        raise RuntimeError('Build requires Python 3.13: py -3.13 build_release.py')
    tag = f'{APP_VERSION}_workbench_{datetime.now():%Y%m%d_%H%M%S}'
    release = ROOT / 'releases' / tag
    release.mkdir(parents=True, exist_ok=False)
    environment = ROOT / '.venv-build-review'
    python = environment / 'Scripts/python.exe'
    process_env = dict(os.environ, PYTHONIOENCODING='utf-8', MPLBACKEND='TkAgg')
    process_env.pop('PYTHONPATH', None)
    with (release / 'build.log').open('w', encoding='utf-8') as log:
        if not python.exists():
            run([sys.executable, '-I', '-m', 'venv', str(environment)], log, env=process_env)
        if not args.skip_install:
            run([str(python), '-I', '-m', 'pip', 'install', '--disable-pip-version-check',
                 '--only-binary=:all:', '-r', 'requirements-build.lock'], log, env=process_env)
        check_script = (
            "import importlib.metadata as d,pathlib;"
            "lines=pathlib.Path('requirements-build.lock').read_text().splitlines();"
            "expected=[x.split('==') for x in lines if '==' in x and not x.startswith('#')];"
            "assert all(d.version(k)==v for k,v in expected), 'Dependency lock mismatch';"
            "import numpy;assert numpy.__version__==d.version('numpy');"
            "print('Locked environment verified')"
        )
        run([str(python), '-I', '-c', check_script], log, env=process_env)
        run([str(python), '-I', '-m', 'pytest', 'tests', '-q', '-p', 'no:cacheprovider',
             '--junitxml', str(release / 'tests.xml')], log, env=process_env)
        run([str(python), '-I', '-m', 'PyInstaller', '--noconfirm',
             '--distpath', str(release), '--workpath', str(ROOT / 'build' / tag),
             '五色光源重建工具.spec'], log, env=process_env)
        package = release / '五色光源重建工具'
        for filename in ('同事版使用说明.txt', 'requirements-build.lock', 'README.md'):
            shutil.copy2(ROOT / filename, package / filename)
        # Keep distributable notes separate from archived reviews and user snapshots.
        shutil.copytree(ROOT / 'docs' / 'release_notes', package / 'docs' / 'release_notes')
        shutil.copy2(ROOT / '快速开始.md', package / '快速开始.md')
        exe = package / '五色光源重建工具.exe'
        hidden = subprocess.STARTUPINFO()
        hidden.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        hidden.wShowWindow = 0
        check_env = dict(process_env, FIVECOLOR_DIAGNOSTIC_DIR=str(release / 'verification_logs'))
        run([str(exe), '--self-check'], log, env=check_env, startupinfo=hidden, timeout=120)
        self_check = (package / 'self_check_result.txt').read_text(encoding='utf-8')
        if not self_check.startswith('SELF_CHECK_OK'):
            raise RuntimeError('Packaged self-check failed')
        inputs = [
            ROOT / name for name in ('five_color_reconstruction_tool.py', 'runtime_support.py',
                                     'spectral_colorimetry.py', 'launch_tool.py', 'workbench_ui.py',
                                     'runtime_diagnostics.py', 'startup_window.py', 'package_integrity.py',
                                     'build_release.py',
                                     'feedback_prediction.py', 'prediction_ui.py',
                                     'plot_presenter.py', 'spectrum_display.py', 'background_workflow.py',
                                     'workbench_layout.py', 'desktop_experience.py', 'native_resize.py',
                                     'ratio_report.py', 'report_metadata.py', 'export_workflow.py',
                                     'group_measurement_report.py',
                                     'calibration_groups.py', 'calibration_groups_ui.py',
                                     'group_transfer.py', 'group_transfer_ui.py',
                                     'session_store.py', 'session_ui.py', 'session_import.py', 'optional_solvers.py',
                                     'production_workflow.py', 'production_ui.py',
                                     'custom_groups.py', 'custom_groups_ui.py',
                                     'group_optimization.py','group_tuning_ui.py',
                                     '五色光源重建工具.spec', 'requirements-build.lock')]
        inputs += sorted((ROOT / 'tests').glob('*.py'))
        inputs += sorted((ROOT / 'data').rglob('*'))
        manifest = {
            'app_version': APP_VERSION, 'build_label': BUILD_LABEL,
            'packaging': 'onedir, external PKG, no UPX; distribute complete ZIP',
            'built_at': datetime.now().isoformat(timespec='seconds'),
            'build_python': sys.version, 'executable_sha256': hashlib.sha256(exe.read_bytes()).hexdigest(),
            'source_and_data_sha256': {
                str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in inputs if path.is_file()},
            'self_check': self_check,
            'test_report': 'tests.xml (in parent release folder)',
        }
        (package / 'build_info.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        from package_integrity import write_distribution
        archive = write_distribution(package, APP_VERSION)
        # Convenience launcher is activated only after tests/build/self-check pass.
        relative_exe = exe.relative_to(ROOT)
        launcher = (
            "$ErrorActionPreference = 'Stop'\n"
            "$releaseExe = Join-Path $PSScriptRoot '" + str(relative_exe).replace("'", "''") + "'\n"
            "Start-Process -WindowStyle Hidden -FilePath $releaseExe -WorkingDirectory (Split-Path -LiteralPath $releaseExe)\n"
        )
        (ROOT / '启动工作台版.ps1').write_text(launcher, encoding='utf-8-sig')
        (ROOT / '启动最新版.cmd').write_text(
            '@echo off\nchcp 65001 >nul\npowershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden '
            '-File "%~dp0启动工作台版.ps1"\n', encoding='utf-8')
    print(json.dumps({'release': str(package), 'executable': str(exe),
                      'distribution_zip': str(archive)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
