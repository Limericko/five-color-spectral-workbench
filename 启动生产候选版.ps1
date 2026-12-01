$ErrorActionPreference = 'Stop'
$program = Join-Path $PSScriptRoot 'releases\2026.12.01.2-RC34_production_20261201_170319\五色光源生产工作台\五色光源生产工作台.exe'
Start-Process -WindowStyle Hidden -FilePath $program -WorkingDirectory (Split-Path -LiteralPath $program)
