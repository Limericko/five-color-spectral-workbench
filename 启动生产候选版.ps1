$ErrorActionPreference = 'Stop'
$program = Join-Path $PSScriptRoot 'releases\2026.11.23.7-RC19_production_20261123_154820\五色光源生产工作台\五色光源生产工作台.exe'
Start-Process -WindowStyle Hidden -FilePath $program -WorkingDirectory (Split-Path -LiteralPath $program)
