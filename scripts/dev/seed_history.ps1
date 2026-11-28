<#
.SYNOPSIS  Seed SYNTHETIC history for the frontend demonstration (Recommendation eligibility + tenant cohort). Local only.
.EXAMPLE   $env:HL_DEMO_EMAIL = 'dana@example.test'; $env:HL_DEMO_PASSWORD = '<the password you registered with>'
           .\scripts\dev\seed_history.ps1 [-HabitName 'Evening walk'] [-Hour 18.5] [-Days 28]
Needs PostgreSQL migrated and the User service running; the full stack (stack.ps1 up) delivers the events to Analytics.
The occurrence scheduler loop (real clock) is paused while the injected-clock seed runs and resumed afterwards, because
it would otherwise close the injected-clock days as MISSED. The host clock is never changed. See seed_history.py.
#>
param([string]$HabitName = 'Evening walk', [double]$Hour = 18.5, [int]$Days = 28, [int]$Colleagues = 3, [string]$Unit = 'minutes', [string]$Target = '30')
. (Join-Path $PSScriptRoot '_common.ps1')
Use-StackDatabase
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
$email = $env:HL_DEMO_EMAIL; $pw = $env:HL_DEMO_PASSWORD
if (-not $email -or -not $pw) { throw 'Set HL_DEMO_EMAIL and HL_DEMO_PASSWORD (environment only) for an already registered account.' }
$schedulerWasRunning = [bool](Get-OwnedProcess 'scheduler' 'hl_activity.maintenance')
if ($schedulerWasRunning) { & (Join-Path $PSScriptRoot 'scheduler.ps1') stop }
Enter-CleanLocalEnv
$env:HL_DEMO_EMAIL = $email; $env:HL_DEMO_PASSWORD = $pw
Push-Location $Repo
try {
    & $Python (Join-Path $PSScriptRoot 'seed_history.py') --habit-name $HabitName --hour $Hour --days $Days --colleagues $Colleagues --unit $Unit --target $Target
    $code = $LASTEXITCODE
}
finally {
    Pop-Location
    Remove-Item Env:HL_DEMO_PASSWORD -ErrorAction SilentlyContinue
    if ($schedulerWasRunning) { & (Join-Path $PSScriptRoot 'scheduler.ps1') start }
}
exit $code
