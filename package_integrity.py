"""Build-time checksums and an independent Windows checker (works without EXE)."""
import hashlib
import json
from pathlib import Path
import zipfile


def sha256_file(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def write_checker(package):
    # A directly supplied PowerShell command requires no change to script
    # execution policy. Paths come from an environment variable, never code.
    command = (
        "$ErrorActionPreference='Stop';"
        "$root=$env:FIVECOLOR_PACKAGE_ROOT;"
        "$lines=[System.Collections.Generic.List[string]]::new();"
        "$lines.Add(('Time: '+(Get-Date -Format o)));"
        "$lines.Add(('OS: '+[Environment]::OSVersion.VersionString));"
        "$lines.Add(('OS64: '+[Environment]::Is64BitOperatingSystem));"
        "$lines.Add(('Package: '+$root));"
        "$bad=0;"
        "try{"
        "$manifest=Get-Content -LiteralPath (Join-Path $root 'package_manifest.json') -Raw -Encoding UTF8|ConvertFrom-Json;"
        "$lines.Add(('Version: '+$manifest.app_version));"
        "foreach($item in $manifest.files.PSObject.Properties){"
        "$path=Join-Path $root $item.Name;"
        "try{"
        "$stream=[System.IO.File]::OpenRead($path);"
        "$sha=[System.Security.Cryptography.SHA256]::Create();"
        "try{$actual=[BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-','')}"
        "finally{$stream.Dispose();$sha.Dispose()};"
        "if($actual -ne $item.Value){throw 'SHA256 mismatch'}"
        "}catch{$bad++;$lines.Add(('FAIL: '+$item.Name+' : '+$_.Exception.Message))}"
        "}"
        "$lines.Add(('Checked files: '+@($manifest.files.PSObject.Properties).Count));"
        "}catch{$bad++;$lines.Add(('FAIL: '+$_.Exception.Message))};"
        "if($bad -eq 0){$lines.Add('PACKAGE_OK - files match the release checksums')}"
        "else{$lines.Add(('PACKAGE_FAILED - '+$bad+' error(s). Extract a fresh complete ZIP into a NEW folder.'))};"
        "$dest=Join-Path $root 'package_check.txt';"
        "try{$lines|Set-Content -LiteralPath $dest -Encoding UTF8}"
        "catch{$dest=Join-Path $env:TEMP ('FiveColor_package_check_'+[Guid]::NewGuid().ToString('N')+'.txt');"
        "$lines|Set-Content -LiteralPath $dest -Encoding UTF8};"
        "$lines|ForEach-Object{Write-Host $_};Write-Host ('Report: '+$dest);"
        "if($bad -gt 0){exit 1}else{exit 0}"
    )
    text = (
        '@echo off\r\nsetlocal\r\nset "FIVECOLOR_PACKAGE_ROOT=%~dp0"\r\n'
        'powershell.exe -NoProfile -Command "' + command + '"\r\n'
        'set "checkResult=%ERRORLEVEL%"\r\n'
        'if not "%~1"=="--no-pause" pause\r\nexit /b %checkResult%\r\n'
    )
    (package / '检查程序包.cmd').write_bytes(text.encode('ascii'))


def write_manifest(package, version):
    document = dict(app_version=version, algorithm='SHA256', files={
        p.relative_to(package).as_posix(): sha256_file(p)
        for p in sorted(package.rglob('*'))
        if p.is_file() and p.name != 'package_manifest.json'
        and 'logs' not in p.relative_to(package).parts
        and p.name not in ('startup_error.log', 'package_check.txt')
    })
    (package/'package_manifest.json').write_text(
        json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
    return document


def write_distribution(package, version):
    write_checker(package)
    document = write_manifest(package, version)
    archive = package.parent / f'{package.name}_{version}_完整包.zip'
    # Only immutable, manifested files are distributed; no local runtime logs.
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zipped:
        for relative in (*document['files'], 'package_manifest.json'):
            path = package / relative
            zipped.write(path, (Path(package.name) / relative).as_posix())
    (archive.with_suffix('.zip.sha256.txt')).write_text(
        f'{sha256_file(archive)}  {archive.name}\n', encoding='utf-8')
    return archive
