<#
.SYNOPSIS  Run the HabitLoop Connect wearable SIMULATOR against the running Integration Service (synthetic data only).
.EXAMPLE   $env:HL_SIM_KEY_ID = '<connection id>'; $env:HL_SIM_SECRET = '<signing secret shown once at connect>'
           .\scripts\dev\simulator.ps1 valid -Target 30 -Unit minutes
           .\scripts\dev\simulator.ps1 duplicate | delayed | invalid | insufficient | bad-signature | tampered | stale | unknown-key
The simulator calls the real HTTP ingestion endpoint (no database access). The secret is read from the environment and is
never printed. See docs/INTEGRATION_SERVICE.md.
#>
param([Parameter(Mandatory)][string]$Scenario, [double]$Value = 30, [double]$Target = 30, [string]$Unit = 'minutes', [string]$Url = "http://127.0.0.1:8004")
. (Join-Path $PSScriptRoot '_common.ps1')
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
$key = $env:HL_SIM_KEY_ID; $secret = $env:HL_SIM_SECRET
Enter-CleanLocalEnv
$env:HL_SIM_KEY_ID = $key; $env:HL_SIM_SECRET = $secret
Push-Location $Repo
try { & $Python -m hl_integration.simulator $Scenario --url $Url --value $Value --target $Target --unit $Unit; exit $LASTEXITCODE }
finally { Pop-Location }
