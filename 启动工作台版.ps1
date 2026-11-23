$ErrorActionPreference = 'Stop'
$releaseExe = Join-Path $PSScriptRoot 'releases\2026.09.23.4_workbench_20260923_161841\五色光源重建工具\五色光源重建工具.exe'
Start-Process -WindowStyle Hidden -FilePath $releaseExe -WorkingDirectory (Split-Path -LiteralPath $releaseExe)
