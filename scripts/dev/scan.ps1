<#
.SYNOPSIS  Hygiene scan of everything Git would add (secrets, keys, account ids, personal/corporate strings).
.EXAMPLE   .\scripts\dev\scan.ps1        # run before every commit; exit code 1 on findings
#>
. (Join-Path $PSScriptRoot '_common.ps1')
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
Enter-CleanLocalEnv
Push-Location $Repo
try { & $Python (Join-Path $PSScriptRoot 'scan_secrets.py'); exit $LASTEXITCODE } finally { Pop-Location }
