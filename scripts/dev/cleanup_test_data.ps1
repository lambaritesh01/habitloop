<#
.SYNOPSIS  Remove SYNTHETIC tenants created by the native HTTP suites / demo seeder (local development database only).
.EXAMPLE   .\scripts\dev\cleanup_test_data.ps1 -Since 2026-11-28T04:00:00Z            # DRY RUN: shows what would be deleted
           .\scripts\dev\cleanup_test_data.ps1 -Since 2026-11-28T04:00:00Z -Apply     # deletes (one transaction)
Only tenants created at or after -Since are touched; stop the application stack first (stack.ps1 down).
Why: the native suites intentionally leave their tenants behind; they accumulate, and every outbox-draining backend test then
has to process them. Connects as the migrator role; credentials are read from the local secrets file and never printed.
#>
param([string]$Since = '', [switch]$Orphans, [string]$FromDb = '', [switch]$Apply, [switch]$AllowDemoDatabase)  # guard: the demonstration database needs an explicit -AllowDemoDatabase
. (Join-Path $PSScriptRoot '_common.ps1')
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
Enter-CleanLocalEnv
if ($DbName -eq 'habitloop' -and -not $AllowDemoDatabase) { throw "Refusing to clean the demonstration database 'habitloop'. Disposable databases (HL_DB_NAME=habitloop_native) are cleaned by dropping them; pass -AllowDemoDatabase only to remove synthetic tenants from the demo database on purpose." }
$e = Read-LocalEnv
if (-not $e.ContainsKey('HL_PW_MIGRATOR')) { throw 'No local credentials: run scripts\dev\pg.ps1 init first.' }
$env:HL_MIGRATOR_DB_URL = "postgresql+psycopg://migrator:$($e['HL_PW_MIGRATOR'])@127.0.0.1:$PgPort/$DbName"
[string[]]$extra = @(); if ($Apply) { $extra += '--apply' }
[string[]]$mode = if ($Orphans) { @('--orphans', '--from-db', $FromDb) } else { @('--since', $Since) }
Push-Location $Repo
try { & $Python (Join-Path $PSScriptRoot 'cleanup_test_data.py') @mode @extra; exit $LASTEXITCODE }
finally { Pop-Location; Remove-Item Env:HL_MIGRATOR_DB_URL -ErrorAction SilentlyContinue }
