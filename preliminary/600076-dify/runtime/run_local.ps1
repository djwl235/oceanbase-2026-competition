$ErrorActionPreference='Stop'
python (Join-Path $PSScriptRoot 'run_local.py') @args
exit $LASTEXITCODE
