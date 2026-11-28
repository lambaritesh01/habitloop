<#
.SYNOPSIS  Seed synthetic demo tenants/users and walk the registration/login/authorization flow.
.EXAMPLE   .\scripts\dev\demo.ps1 seed     # create demo tenants (idempotent); credentials stay outside the repo
           .\scripts\dev\demo.ps1 flow     # run the live walkthrough against the running User Service
           .\scripts\dev\demo.ps1 challenge # Challenge + local event pipeline demonstration (needs user, activity, challenge running)
           .\scripts\dev\demo.ps1 integration # Integration + simulator + Lambda + pipeline demonstration (needs user, activity, challenge, integration running)
           .\scripts\dev\demo.ps1 analytics # Analytics + DynamoDB projection + rebuild demonstration (needs the emulator and all five services running)
           .\scripts\dev\demo.ps1 recommendation # Recommendation + R1-R3 + acceptance demonstration (needs the emulator and user, activity, integration, analytics, recommendation running)
           .\scripts\dev\demo.ps1 activity # Activity Service demonstration (needs user + activity services running)
Requires PostgreSQL migrated (migrate.ps1) and the User Service running (services.ps1 start -Only user).
#>
param([Parameter(Mandatory)][ValidateSet('seed', 'flow', 'activity', 'challenge', 'integration', 'analytics', 'recommendation', 'all')][string]$Action)
. (Join-Path $PSScriptRoot '_common.ps1')
Use-StackDatabase   # a demonstration run attaches to the live stack: use the database that stack uses
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
Enter-CleanLocalEnv
Push-Location $Repo
try {
    if ($Action -in 'seed', 'all') { & $Python (Join-Path $PSScriptRoot 'seed_demo.py'); if ($LASTEXITCODE) { exit $LASTEXITCODE } }
    if ($Action -in 'flow', 'all') { & $Python (Join-Path $PSScriptRoot 'demo_user_flow.py'); if ($LASTEXITCODE) { exit $LASTEXITCODE } }
    if ($Action -in 'activity', 'all') { & $Python (Join-Path $PSScriptRoot 'demo_activity_flow.py'); if ($LASTEXITCODE) { exit $LASTEXITCODE } }
    if ($Action -in 'challenge', 'all') { & $Python (Join-Path $PSScriptRoot 'demo_challenge_flow.py'); if ($LASTEXITCODE) { exit $LASTEXITCODE } }
    if ($Action -in 'integration', 'all') { & $Python (Join-Path $PSScriptRoot 'demo_integration_flow.py'); if ($LASTEXITCODE) { exit $LASTEXITCODE } }
    if ($Action -in 'analytics', 'all') { & $Python (Join-Path $PSScriptRoot 'demo_analytics_flow.py'); if ($LASTEXITCODE) { exit $LASTEXITCODE } }
    if ($Action -in 'recommendation', 'all') { & $Python (Join-Path $PSScriptRoot 'demo_recommendation_flow.py'); exit $LASTEXITCODE }
}
finally { Pop-Location }
