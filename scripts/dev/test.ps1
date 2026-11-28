<#
.SYNOPSIS  Run the automated tests from a clean, local-only environment.
.EXAMPLE   .\scripts\dev\test.ps1                 # unit/smoke (no database needed)
           .\scripts\dev\test.ps1 -Integration    # also DB/migration/role tests + moto (PostgreSQL must be running)
           .\scripts\dev\test.ps1 -Lint           # ruff + mypy
Isolation (Phase 5): -Integration never touches the long-lived demonstration database "habitloop". It creates a
run-scoped disposable database habitloop_test_<id> (bootstrap + migrations), runs pytest against it, and drops it in a
finally block (success, failure and Ctrl+C). A crash that skips the finally block leaves an idle database that
.\scripts\dev\testdb.ps1 prune removes. -TimeoutMinutes bounds the whole pytest run (default 45; the run is stopped by
its own PID tree). -Shared runs against the database named by HL_DB_NAME instead (must be a disposable name).
#>
param([switch]$Integration, [switch]$Lint, [switch]$Shared, [int]$TimeoutMinutes = 45, [string[]]$Select = @())  # -Select: extra pytest selectors (paths, -k expr) for a subset
. (Join-Path $PSScriptRoot '_common.ps1')
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
Enter-CleanLocalEnv
$pytestArgs = @('-m', 'pytest', '-q', '--durations=15')
$runDb = $null
if ($Integration) {
    $e = Read-LocalEnv
    if (-not $e.ContainsKey('HL_PW_MIGRATOR')) { throw 'No local credentials: run scripts\dev\pg.ps1 init first.' }
    if ($Shared) { Assert-DisposableDb $DbName; $testDb = $DbName }
    else {
        $testDb = 'habitloop_test_' + ([guid]::NewGuid().ToString('N').Substring(0, 8))
        & (Join-Path $PSScriptRoot 'testdb.ps1') create -Name $testDb
        if ($LASTEXITCODE) { throw 'could not create the run database' }
        $runDb = $testDb
    }
    $env:HL_TEST_MIGRATOR_URL = "postgresql+psycopg://migrator:$($e['HL_PW_MIGRATOR'])@127.0.0.1:$PgPort/$testDb"
    $env:HL_TEST_SUPERUSER_URL = "postgresql+psycopg://postgres:$($e['HL_PG_SUPERUSER_PASSWORD'])@127.0.0.1:$PgPort/postgres"
    $env:HL_TEST_PSQL = Join-Path $PgBin 'psql.exe'
    $env:HL_TEST_LOCAL_ENV_FILE = $Secrets
    foreach ($s in $Schemas.Keys) {
        Set-Item "Env:HL_TEST_DB_URL_$($s.ToUpper())" "postgresql+psycopg://svc_${s}:$($e["HL_PW_SVC_$($s.ToUpper())"])@127.0.0.1:$PgPort/$testDb"
    }
    foreach ($r in $ExtraRoles) {
        $n = $r -replace '^svc_', ''
        Set-Item "Env:HL_TEST_DB_URL_$($n.ToUpper())" "postgresql+psycopg://${r}:$($e["HL_PW_$($r.ToUpper())"])@127.0.0.1:$PgPort/$testDb"
    }
    Write-Host "test database: $testDb"
}
else { $pytestArgs += @('-m', 'not integration') }
Push-Location $Repo
$code = 1
try {
    if ($Lint) {
        & $Python -m ruff check .; if ($LASTEXITCODE) { exit $LASTEXITCODE }
        & $Python -m ruff format --check .; if ($LASTEXITCODE) { exit $LASTEXITCODE }
        & $Python -m mypy libs services tests; exit $LASTEXITCODE
    }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $p = Start-Process -FilePath $Python -ArgumentList ((@($pytestArgs) + @($Select)) | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -NoNewWindow -PassThru
    $null = $p.Handle   # cache the process handle: without it ExitCode can read as empty after WaitForExit
    if (-not $p.WaitForExit($TimeoutMinutes * 60000)) {
        Write-Host "TIMEOUT after $TimeoutMinutes min: stopping this run's pytest process tree (pid $($p.Id))"
        & taskkill.exe /PID $p.Id /T /F *> $null
        $code = 124
    }
    else { $p.WaitForExit(); $code = [int]$p.ExitCode }
    Write-Host ("pytest finished in {0:n0} s, exit code {1}" -f $sw.Elapsed.TotalSeconds, $code)
}
finally {
    Pop-Location
    if ($runDb) { try { & (Join-Path $PSScriptRoot 'testdb.ps1') drop -Name $runDb } catch { Write-Warning "could not drop $runDb : $_ (run testdb.ps1 prune)" } }
}
exit $code
