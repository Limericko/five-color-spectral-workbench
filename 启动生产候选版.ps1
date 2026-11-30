$ErrorActionPreference = 'Stop'
$program = Join-Path $PSScriptRoot 'releases\2026.11.30.1-RC32_production_20261130_220548\五色光源生产工作台\五色光源生产工作台.exe'
Start-Process -WindowStyle Hidden -FilePath $program -WorkingDirectory (Split-Path -LiteralPath $program)
