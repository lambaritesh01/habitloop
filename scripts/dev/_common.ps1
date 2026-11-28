# Shared helpers for the HabitLoop native development scripts (dot-source, do not run directly).
# Runtimes live OUTSIDE the repository (cloud-synced folders break npm): %LOCALAPPDATA%\NAGP-AWS\habitloop
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$script:Repo     = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$script:Runtime  = Join-Path $env:LOCALAPPDATA 'NAGP-AWS\habitloop'
$script:PgRoot   = Join-Path $Runtime 'pg\pgsql'
$script:PgBin    = Join-Path $PgRoot 'bin'
$script:PgData   = Join-Path $Runtime 'pgdata'
$script:PgPort   = 54329
$script:RunDir   = Join-Path $Runtime 'run'
$script:LogDir   = Join-Path $Runtime 'logs'
$script:Secrets  = Join-Path $Runtime 'secrets\local.env'
$script:VenvDir  = Join-Path $Runtime 'venv'
$script:Python   = Join-Path $VenvDir 'Scripts\python.exe'
$script:MotoPort = 5000
# Database selection (Phase 5 test isolation). Default = the long-lived local/demo database "habitloop".
# Disposable databases (habitloop_test_<id> for pytest runs, habitloop_native for the native HTTP stack) are chosen with
# HL_DB_NAME; anything else is refused so a typo can never point a script at an unrelated database.
$script:DbName = if ($env:HL_DB_NAME) { $env:HL_DB_NAME } else { 'habitloop' }
$script:DisposableDbPattern = '^habitloop_(test|native|clean)(_[a-z0-9]{1,16})?$'
if ($DbName -ne 'habitloop' -and $DbName -notmatch $DisposableDbPattern) { throw "HL_DB_NAME '$DbName' is not an allowed HabitLoop database name." }
function Assert-DisposableDb([string]$Name) {
    if ($Name -notmatch $DisposableDbPattern) { throw "Refusing: '$Name' is not a disposable HabitLoop test database (pattern $DisposableDbPattern)." }
}
# slug -> port (single source of truth for Python is habitloop_common.config.SERVICES;
# tests/test_script_consistency.py keeps these in sync)
$script:Services = [ordered]@{ user = 8001; activity = 8002; challenge = 8003; integration = 8004; analytics = 8005; recommendation = 8006 }
$script:ExtraRoles = @('svc_relay', 'svc_scheduler', 'svc_challenge_worker', 'svc_integration_worker', 'svc_analytics_operator')   # background-job roles (not APIs)
$script:Schemas  = [ordered]@{ user = 'users'; activity = 'activity'; challenge = 'challenge'; integration = 'integration'; recommendation = 'recommendation' }

foreach ($d in @($RunDir, $LogDir, (Split-Path $Secrets))) { if (-not (Test-Path $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null } }

function Read-LocalEnv {
    $map = @{}
    if (Test-Path $Secrets) {
        Get-Content $Secrets | Where-Object { $_ -match '^\s*[A-Za-z_][A-Za-z0-9_]*=' } | ForEach-Object {
            $k, $v = $_ -split '=', 2
            $map[$k.Trim()] = $v.Trim()
        }
    }
    return $map
}

function Enter-CleanLocalEnv {
    # Fail-closed: drop every inherited AWS variable (this laptop exports a corporate AWS_PROFILE and
    # CA bundle) and pin dummy emulator credentials. Affects only the current script process.
    Get-ChildItem Env: | Where-Object { $_.Name -like 'AWS_*' } | ForEach-Object { Remove-Item "Env:$($_.Name)" -ErrorAction SilentlyContinue }
    $env:HL_ENV = 'local'
    # Export only an explicit/non-default selection: leaving the demo default UNSET lets stack-attached children follow the live
    # stack's database (Use-StackDatabase) instead of treating the default as an explicit override.
    if ($DbName -ne 'habitloop') { $env:HL_DB_NAME = $DbName }
    $env:AWS_ACCESS_KEY_ID = 'local'
    $env:AWS_SECRET_ACCESS_KEY = 'local'
    $env:AWS_DEFAULT_REGION = 'us-east-1'
    $env:AWS_CONFIG_FILE = 'NUL'
    $env:AWS_SHARED_CREDENTIALS_FILE = 'NUL'
    $env:PYTHONUTF8 = '1'
}

function Assert-Tool([string]$Path, [string]$Hint) {
    if (-not (Test-Path $Path)) { throw "Missing: $Path. $Hint" }
}

function Get-PidFile([string]$Name) { Join-Path $RunDir "$Name.pid" }

function Test-PortFree([int]$Port) {
    $l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
    try { $l.Start(); return $true } catch { return $false } finally { try { $l.Stop() } catch {} }
}

function Get-OwnedProcess([string]$Name, [string[]]$CommandMarker) {
    # Return the process recorded in our pid file ONLY if its command line still matches what we
    # started; never touches unrelated processes.
    $f = Get-PidFile $Name
    if (-not (Test-Path $f)) { return $null }
    $procId = [int](Get-Content $f -Raw).Trim()
    $cim = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
    if ($cim -and $cim.CommandLine -and ($CommandMarker | Where-Object { $cim.CommandLine.Contains($_) })) { return Get-Process -Id $procId -ErrorAction SilentlyContinue }
    Remove-Item $f -Force -ErrorAction SilentlyContinue
    return $null
}

function Use-StackDatabase {
    # For scripts that ATTACH to a running stack (seeding, event loops, analytics operator, scheduler): follow the database the live
    # stack is bound to (recorded in run\stack.db by stack.ps1), unless HL_DB_NAME was set explicitly. Prevents writing synthetic
    # data into a different database than the one the running services read. Stale records are ignored (frontend must be alive).
    $f = Join-Path $RunDir 'stack.db'
    if ($env:HL_DB_NAME -or -not (Test-Path $f)) { return }
    if (-not (Get-OwnedProcess 'frontend' @('vite', 'build'))) { return }
    $name = (Get-Content $f -Raw).Trim()
    if ($name -eq 'habitloop' -or $name -match $DisposableDbPattern) { $script:DbName = $name }
}
