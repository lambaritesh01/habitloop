<#
.SYNOPSIS  Portable PostgreSQL 17 for native HabitLoop development (no service, no admin, loopback only).
.EXAMPLE   .\scripts\dev\pg.ps1 init      # first time: initdb + roles/schemas + start
           .\scripts\dev\pg.ps1 start | stop | status | psql
Binaries: %LOCALAPPDATA%\NAGP-AWS\habitloop\pg\pgsql   Data: ...\pgdata   Credentials: ...\secrets\local.env
#>
param([Parameter(Mandatory)][ValidateSet('init', 'start', 'stop', 'status', 'psql')][string]$Action)
. (Join-Path $PSScriptRoot '_common.ps1')

$pgctl = Join-Path $PgBin 'pg_ctl.exe'; $initdb = Join-Path $PgBin 'initdb.exe'
$psql = Join-Path $PgBin 'psql.exe'; $isready = Join-Path $PgBin 'pg_isready.exe'
Assert-Tool $pgctl 'Download/verify portable PostgreSQL first (see docs/LOCAL_DEVELOPMENT.md).'
$log = Join-Path $LogDir 'postgres.log'

function New-Secret { -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 28 | ForEach-Object { [char]$_ }) }

function Test-PgRunning { & $pgctl status -D $PgData *> $null; return ($LASTEXITCODE -eq 0) }

function Start-Pg {
    if (Test-PgRunning) { Write-Host "PostgreSQL already running on 127.0.0.1:$PgPort"; return }
    if (-not (Test-PortFree $PgPort)) { throw "Port $PgPort is already in use by another program; refusing to start." }
    # Redirect to a FILE (not a pipe): the long-lived server would otherwise inherit the pipe handle
    # and block any caller that waits for end-of-output.
    $out = Join-Path $LogDir 'pg_ctl.out'
    & cmd.exe /c "`"$pgctl`" start -D `"$PgData`" -l `"$log`" -w -t 60 -o `"-p $PgPort`" > `"$out`" 2>&1"
    if ($LASTEXITCODE -ne 0) { throw "pg_ctl start failed; see $log and $out" }
    Write-Host "PostgreSQL started on 127.0.0.1:$PgPort (log: $log)"
}

switch ($Action) {
    'init' {
        $envMap = Read-LocalEnv
        $AllRoles = @('migrator') + @($Schemas.Keys | ForEach-Object { "svc_$_" }) + $ExtraRoles
        if (-not (Test-Path (Join-Path $PgData 'PG_VERSION'))) {
            if (-not $envMap.ContainsKey('HL_PG_SUPERUSER_PASSWORD')) {
                $lines = @("HL_PG_PORT=$PgPort", "HL_PG_SUPERUSER_PASSWORD=$(New-Secret)")
                foreach ($r in $AllRoles) { $lines += "HL_PW_$($r.ToUpper())=$(New-Secret)" }
                Set-Content -Path $Secrets -Value $lines -Encoding ascii
                Write-Host "Generated credentials -> $Secrets (outside the repository; not printed)"
                $envMap = Read-LocalEnv
            }
            $pw = Join-Path $RunDir 'pg.pwfile'
            Set-Content -Path $pw -Value $envMap['HL_PG_SUPERUSER_PASSWORD'] -Encoding ascii -NoNewline
            try { & $initdb -D $PgData -U postgres -E UTF8 --locale=C --auth=scram-sha-256 --pwfile=$pw | Out-Null } finally { Remove-Item $pw -Force -ErrorAction SilentlyContinue }
            if ($LASTEXITCODE -ne 0) { throw 'initdb failed' }
            Add-Content (Join-Path $PgData 'postgresql.conf') @"

# --- HabitLoop local development overrides ---
listen_addresses = '127.0.0.1'
port = $PgPort
max_connections = 50
shared_buffers = 64MB
password_encryption = scram-sha-256
"@
            Write-Host 'initdb complete.'
        }
        else { Write-Host 'Data directory already initialised.' }
        Start-Pg
        $envMap = Read-LocalEnv
        foreach ($r in $ExtraRoles) {  # roles added after the first init: generate their passwords once
            if (-not $envMap.ContainsKey("HL_PW_$($r.ToUpper())")) { Add-Content -Path $Secrets -Value "HL_PW_$($r.ToUpper())=$(New-Secret)" -Encoding ascii }
        }
        $envMap = Read-LocalEnv
        $env:PGPASSWORD = $envMap['HL_PG_SUPERUSER_PASSWORD']
        $exists = & $psql -h 127.0.0.1 -p $PgPort -U postgres -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='habitloop'"
        if ($exists -ne '1') { & $psql -h 127.0.0.1 -p $PgPort -U postgres -d postgres -v ON_ERROR_STOP=1 -c 'CREATE DATABASE habitloop' | Out-Null }
        $vars = @()
        foreach ($r in $AllRoles) {
            $key = if ($r -eq 'migrator') { 'migrator_pw' } else { "$($r)_pw" }
            $vars += @('-v', "$key=$($envMap["HL_PW_$($r.ToUpper())"])")
        }
        & $psql -h 127.0.0.1 -p $PgPort -U postgres -d habitloop -v ON_ERROR_STOP=1 @vars -f (Join-Path $Repo 'infra\db\bootstrap.sql') | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'bootstrap.sql failed' }
        Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
        Write-Host 'Bootstrap applied: database habitloop, 5 schemas, 11 roles.'
    }
    'start' { Start-Pg }
    'stop' {
        if (Test-PgRunning) { & $pgctl stop -D $PgData -m fast -w | Out-Null; Write-Host 'PostgreSQL stopped.' } else { Write-Host 'PostgreSQL is not running.' }
    }
    'status' {
        if (Test-PgRunning) { & $isready -h 127.0.0.1 -p $PgPort } else { Write-Host 'PostgreSQL is not running.'; exit 1 }
    }
    'psql' {
        $envMap = Read-LocalEnv; $env:PGPASSWORD = $envMap['HL_PG_SUPERUSER_PASSWORD']
        try { & $psql -h 127.0.0.1 -p $PgPort -U postgres -d habitloop } finally { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
    }
}
