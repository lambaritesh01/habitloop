<#
.SYNOPSIS  Analytics operator tooling against the LOCAL emulator (never available over HTTP, never AWS).
.EXAMPLE   .\scripts\dev\emulators.ps1 start
           .\scripts\dev\analytics.ps1 init                                  # create the local DynamoDB table and queues
           .\scripts\dev\analytics.ps1 refresh                               # recompute summaries computed for an earlier date
           .\scripts\dev\analytics.ps1 rebuild -Tenant <id> -User <id>       # rebuild one user from the authoritative snapshot
           .\scripts\dev\analytics.ps1 rebuild -Challenges                   # rebuild challenge/participation projections
           .\scripts\dev\analytics.ps1 rebuild -All
`rebuild` uses the svc_analytics_operator role (read-only export functions, no table privileges).
#>
param([Parameter(Mandatory)][ValidateSet('init', 'refresh', 'rebuild')][string]$Action, [string]$Tenant, [string]$User, [switch]$Challenges, [switch]$All)
. (Join-Path $PSScriptRoot '_common.ps1')
Use-StackDatabase
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
Enter-CleanLocalEnv
$e = Read-LocalEnv
if (-not (Get-OwnedProcess 'moto' 'moto.server')) { throw 'The local emulator is not running: .\scripts\dev\emulators.ps1 start' }
$env:HL_DYNAMODB_ENDPOINT = "http://127.0.0.1:$MotoPort"
$env:HL_SQS_ENDPOINT = "http://127.0.0.1:$MotoPort"
if ($Action -eq 'rebuild') {
    if (-not $e.ContainsKey('HL_PW_SVC_ANALYTICS_OPERATOR')) { throw 'HL_PW_SVC_ANALYTICS_OPERATOR missing; run pg.ps1 init first.' }
    $env:HL_ANALYTICS_OPERATOR_DB_URL = "postgresql+psycopg://svc_analytics_operator:$($e['HL_PW_SVC_ANALYTICS_OPERATOR'])@127.0.0.1:$PgPort/$DbName"
}
$args2 = @('-m', 'hl_analytics.ops', $Action)
if ($Action -eq 'rebuild') {
    if ($All) { $args2 += '--all' } elseif ($Challenges) { $args2 += '--challenges' } elseif ($Tenant -and $User) { $args2 += @('--tenant', $Tenant, '--user', $User) }
    else { throw 'rebuild needs -Tenant and -User, -Challenges or -All' }
}
Push-Location $Repo
try { & $Python @args2; exit $LASTEXITCODE }
finally { Pop-Location }
