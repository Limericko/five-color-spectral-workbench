$ErrorActionPreference = 'Stop'
$program = Join-Path $PSScriptRoot 'releases\2026.11.23.9-RC21_production_20261123_171432\五色光源生产工作台\五色光源生产工作台.exe'
Start-Process -WindowStyle Hidden -FilePath $program -WorkingDirectory (Split-Path -LiteralPath $program)
