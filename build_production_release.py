"""Build a tested candidate without replacing the current production launcher."""
import argparse
from datetime import datetime
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from package_integrity import write_distribution
from runtime_support import APP_VERSION as VERSION, BUILD_LABEL

ROOT = Path(__file__).resolve().parent


def run(command, log, env, **kwargs):
    result = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env, **kwargs)
    log.flush()
    if result.returncode:
        raise RuntimeError(f'命令失败（{result.returncode}），见 {log.name}')


def validate_report(root, name):
    modules = {p.stem for p in (ROOT / 'tests').glob('test_*.py')
               if (p.name == 'test_qt_production.py') == (name == 'qt.xml')}
    tested = set()
    for suite in root.iter('testsuite'):
        cases = suite.findall('testcase')
        if (not cases or len(cases) != int(suite.attrib['tests'])
                or any(int(suite.attrib[k]) for k in ('failures', 'errors', 'skipped'))
                or any(suite.find('testcase/' + k) is not None for k in ('skipped', 'error', 'failure'))):
            raise RuntimeError(f'{name} 包含未通过的测试或测试数量不符。')
        for case in cases:
            tested.update(part for part in case.attrib['classname'].split('.') if part in modules)
    if not modules or tested != modules:
        raise RuntimeError(f'{name} 未覆盖测试模块：{sorted(modules - tested)}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--signtool', type=Path, help='Absolute path to Windows SDK signtool.exe.')
    parser.add_argument('--certificate-thumbprint', help='Signing certificate in CurrentUser/My.')
    parser.add_argument('--timestamp-url', help='RFC 3161 timestamp service for the signing certificate.')
    parser.add_argument('--verified-tests', type=Path,
                        help='Use a fresh passing JUnit report whose source hashes match its sibling tests_source.json.')
    args = parser.parse_args()
    signing = (args.signtool, args.certificate_thumbprint, args.timestamp_url)
    if any(signing) and not all(signing):
        parser.error('签名需要同时指定 --signtool、--certificate-thumbprint 和 --timestamp-url。')
    if args.signtool and not (args.signtool.is_absolute() and args.signtool.is_file()):
        parser.error('--signtool 需要已安装工具的绝对路径。')
    if sys.platform != 'win32' or sys.maxsize <= 2**32 or sys.version_info[:2] != (3, 13):
        raise RuntimeError('使用 Windows x64 的专用 Python 3.13 构建环境。')
    for lock in ('requirements-build.lock', 'requirements-production.lock'):
        for line in (ROOT / lock).read_text(encoding='utf-8').splitlines():
            if '==' in line and not line.startswith('#'):
                name, version = line.split('==')
                if importlib.metadata.version(name) != version:
                    raise RuntimeError(f'依赖版本不匹配：{name}')
    tag = VERSION + '_production_' + datetime.now().strftime('%Y%m%d_%H%M%S')
    release = ROOT / 'releases' / tag
    release.mkdir(parents=True)
    env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1',
               FIVECOLOR_DIAGNOSTIC_DIR=str(release / 'verification_logs'))
    env.pop('PYTHONPATH', None)
    env.pop('MPLBACKEND', None)
    # DLL discovery must not pick up unrelated Poppler/libheif/Conda libraries
    # from a developer application's PATH (ICU has incompatible export names).
    windows = Path(os.environ['SystemRoot'])
    env['PATH'] = os.pathsep.join((str(Path(sys.executable).parent), sys.base_prefix,
                                  str(windows / 'System32'),
                                  str(windows / 'System32/WindowsPowerShell/v1.0'), str(windows)))
    inputs = sorted(ROOT.glob('*.py')) + sorted(ROOT.glob('*.spec')) + sorted(ROOT.glob('*.lock'))
    inputs += sorted((ROOT / 'tests').glob('*.py'))
    inputs.extend(sorted(path for path in (ROOT / 'data').rglob('*') if path.is_file()))
    hashes = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
    with (release / 'build.log').open('w', encoding='utf-8') as log:
        if args.verified_tests:
            import xml.etree.ElementTree as ET
            for name in ('regression.xml', 'qt.xml'):
                source = args.verified_tests.parent / name
                root = ET.parse(source).getroot()
                validate_report(root, name)
                shutil.copy2(source, release / name)
            recorded = json.loads((args.verified_tests.parent / 'tests_source.json').read_text(encoding='utf-8'))
            if recorded != hashes:
                raise RuntimeError('测试后源码有变动，请重新验证。')
        else:
            test_env = dict(env)
            test_env.pop('FIVECOLOR_DIAGNOSTIC_DIR', None)
            # Historical Tk fixtures create hundreds of Tcl interpreters. Run
            # modules serially in fresh processes, just as Qt has its own process.
            # This is isolation, not a retry or a skipped test.
            import xml.etree.ElementTree as ET
            combined = ET.Element('testsuites')
            reports = release / 'test_modules'
            reports.mkdir()
            for module in sorted((ROOT / 'tests').glob('test_*.py')):
                if module.name == 'test_qt_production.py':
                    continue
                report = reports / (module.stem + '.xml')
                run([sys.executable, '-B', '-m', 'pytest', str(module), '-q', '-p', 'no:cacheprovider',
                     '--junitxml', str(report)], log, test_env)
                parsed = ET.parse(report).getroot()
                combined.extend(list(parsed) if parsed.tag == 'testsuites' else [parsed])
            ET.ElementTree(combined).write(release / 'regression.xml', encoding='utf-8', xml_declaration=True)
            run([sys.executable, '-B', '-m', 'pytest', 'tests/test_qt_production.py', '-q',
                 '-p', 'no:cacheprovider', '--junitxml', str(release / 'qt.xml')], log, env)
            for name in ('regression.xml', 'qt.xml'):
                validate_report(ET.parse(release / name).getroot(), name)
        (release / 'tests_source.json').write_text(json.dumps(hashes, ensure_ascii=False, indent=2), encoding='utf-8')
        run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--distpath', str(release),
             '--workpath', str(release / '_build'), 'production_workbench.spec'], log, env)
        package = release / '五色光源生产工作台'
        exe = package / '五色光源生产工作台.exe'
        if args.signtool:
            run([str(args.signtool), 'sign', '/sha1', args.certificate_thumbprint, '/fd', 'SHA256',
                 '/tr', args.timestamp_url, '/td', 'SHA256', str(exe)], log, env)
            run([str(args.signtool), 'verify', '/pa', '/v', str(exe)], log, env)
        for name in ('requirements-build.lock', 'requirements-production.lock'):
            shutil.copy2(ROOT / name, package / name)
        shutil.copy2(ROOT / 'docs/生产工作台使用说明.md', package / '使用说明.md')
        shutil.copytree(ROOT / 'docs/third_party', package / '第三方许可')
        # Preserve installed distribution licenses/notices, not developer tests.
        for distribution in importlib.metadata.distributions():
            for item in distribution.files or ():
                text = str(item).lower()
                if ('.dist-info/' in text and any(word in text for word in ('license', 'copying', 'notice'))
                        and Path(distribution.locate_file(item)).is_file()):
                    target = package / '第三方许可' / distribution.metadata['Name'] / Path(str(item)).name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(distribution.locate_file(item), target)
        # Full source enables inspection/rebuilding and replacing dynamic Qt libraries.
        sources = package / '应用源码'
        sources.mkdir()
        for name in ('production_workbench.spec', 'build_production_release.py',
                     'requirements-build.lock', 'requirements-production.lock'):
            shutil.copy2(ROOT / name, sources / name)
        for path in ROOT.glob('*.py'):
            if path.name.startswith(('qt_', 'production_')) or path.name in (
                'launch_production.py', 'spectral_core.py', 'spectral_colorimetry.py',
                'runtime_support.py', 'runtime_diagnostics.py', 'feedback_prediction.py',
                'optional_solvers.py', 'session_store.py', 'session_import.py',
                'group_transfer.py', 'group_optimization.py', 'group_measurement_report.py',
                'custom_groups.py', 'calibration_groups.py', 'spectrum_display.py',
                'ratio_report.py', 'report_metadata.py', 'package_integrity.py'):
                shutil.copy2(path, sources / path.name)
        shutil.copytree(ROOT / 'data', sources / 'data')
        shutil.copytree(ROOT / 'tests', sources / 'tests',
                        ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache'))
        # Legacy source remains a regression fixture, excluded from the new executable.
        for path in ROOT.glob('*.py'):
            if not (sources / path.name).exists():
                shutil.copy2(path, sources / path.name)
        for path in ROOT.glob('*.spec'):
            if not (sources / path.name).exists():
                shutil.copy2(path, sources / path.name)
        shutil.copy2(ROOT / 'docs/生产工作台使用说明.md', sources / '生产工作台使用说明.md')
        (sources / 'docs').mkdir(exist_ok=True)
        shutil.copy2(ROOT / 'docs/生产工作台使用说明.md', sources / 'docs/生产工作台使用说明.md')
        shutil.copytree(ROOT / 'docs/third_party', sources / 'docs/third_party')
        hidden = subprocess.STARTUPINFO()
        hidden.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        hidden.wShowWindow = 0
        forbidden = [p for p in package.rglob('*') if p.name.lower() in ('_tkinter.pyd', 'tk86t.dll', 'tcl86t.dll')]
        if forbidden:
            raise RuntimeError(f'新包混入Tk依赖：{forbidden}')
        if any((package / '_internal').rglob('icu*.dll')):
            raise RuntimeError('意外打包非系统ICU；请核对依赖来源，禁止交付。')
        (package / 'build_info.json').write_text(json.dumps(dict(
            app_version=VERSION, build_label=BUILD_LABEL, built_at=datetime.now().isoformat(),
            signing_certificate=args.certificate_thumbprint,
            python=sys.version, source_and_data_sha256=hashes,
            validation='local tests + packaged self-check; target-machine, real-DPI, 8h soak pending',
            packaging='onedir / external PKG / Qt-only / no UPX'), ensure_ascii=False, indent=2), encoding='utf-8')
        run([str(exe), '--self-check'], log, env, startupinfo=hidden, timeout=150)
        result_file = package / 'production_self_check_result.txt'
        if not result_file.is_file() or result_file.read_text(encoding='utf-8').strip() != 'PRODUCTION_SELF_CHECK_OK':
            raise RuntimeError('候选包自检结果缺失。')
        archive = write_distribution(package, VERSION)
        relative = exe.relative_to(ROOT)
        (ROOT / '启动生产候选版.ps1').write_text(
            "$ErrorActionPreference = 'Stop'\n"
            "$program = Join-Path $PSScriptRoot '" + str(relative).replace("'", "''") + "'\n"
            "Start-Process -WindowStyle Hidden -FilePath $program -WorkingDirectory (Split-Path -LiteralPath $program)\n",
            encoding='utf-8-sig')
        (ROOT / '启动生产候选版.cmd').write_text(
            '@echo off\nchcp 65001 >nul\npowershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden '
            '-File "%~dp0启动生产候选版.ps1"\n', encoding='utf-8')
    print(json.dumps(dict(package=str(package), zip=str(archive)), ensure_ascii=False))


if __name__ == '__main__':
    main()
