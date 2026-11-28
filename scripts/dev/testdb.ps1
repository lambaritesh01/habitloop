<#
.SYNOPSIS  Lifecycle of DISPOSABLE HabitLoop databases (Phase 5 test isolation). Local PostgreSQL only.
.EXAMPLE   .\scripts\dev\testdb.ps1 create -Name habitloop_native     # CREATE DATABASE + bootstrap.sql + all migrations
           .\scripts\dev\testdb.ps1 counts [-Name habitloop_native]    # row counts that reveal accumulation (all HabitLoop databases if omitted)
           .\scripts\dev\testdb.ps1 list
           .\scripts\dev\testdb.ps1 drop -Name habitloop_test_ab12cd   # DROP DATABASE ... WITH (FORCE)
           .\scripts\dev\testdb.ps1 prune                              # DRY RUN: idle disposable databases that a crashed run left behind
           .\scripts\dev\testdb.ps1 prune -Apply                       # drops exactly those
Safety: only names matching habitloop_(test|native|clean)[_suffix] can be created or dropped; the long-lived "habitloop"
(demonstration) database and every other database are refused. prune skips any database that still has a connection,
so it can never pull the floor from under another active run.
#>
param([Parameter(Mandatory)][ValidateSet('create', 'drop', 'list', 'counts', 'prune')][string]$Action, [string]$Name = '', [switch]$Apply)
. (Join-Path $PSScriptRoot '_common.ps1')
$psql = Join-Path $PgBin 'psql.exe'
Assert-Tool $psql 'Portable PostgreSQL is not installed.'
$e = Read-LocalEnv
if (-not $e.ContainsKey('HL_PG_SUPERUSER_PASSWORD')) { throw 'No local credentials: run scripts\dev\pg.ps1 init first.' }

function Invoke-Psql([string]$Db, [string]$Sql) {
    $env:PGPASSWORD = $e['HL_PG_SUPERUSER_PASSWORD']
    try {
        $out = & $psql -h 127.0.0.1 -p $PgPort -U postgres -d $Db -v ON_ERROR_STOP=1 -tA -F '|' -c $Sql 2>&1
        if ($LASTEXITCODE -ne 0) { throw "psql failed: $out" }
        return $out
    }
    finally { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
}
function Get-HabitLoopDatabases { @(Invoke-Psql 'postgres' "SELECT datname FROM pg_database WHERE datname = 'habitloop' OR datname ~ '^habitloop_' ORDER BY 1") }

switch ($Action) {
    'create' {
        Assert-DisposableDb $Name
        if ((Invoke-Psql 'postgres' "SELECT 1 FROM pg_database WHERE datname='$Name'") -eq '1') { Write-Host "$Name already exists (kept)"; return }
        Invoke-Psql 'postgres' "CREATE DATABASE `"$Name`"" | Out-Null
        $vars = @()
        $roles = @('migrator') + @($Schemas.Keys | ForEach-Object { "svc_$_" }) + $ExtraRoles
        foreach ($r in $roles) { $k = if ($r -eq 'migrator') { 'migrator_pw' } else { "$($r)_pw" }; $vars += @('-v', "$k=$($e["HL_PW_$($r.ToUpper())"])") }
        $env:PGPASSWORD = $e['HL_PG_SUPERUSER_PASSWORD']
        try { & $psql -h 127.0.0.1 -p $PgPort -U postgres -d $Name -v ON_ERROR_STOP=1 @vars -f (Join-Path $Repo 'infra\db\bootstrap.sql') | Out-Null; $bs = $LASTEXITCODE }
        finally { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
        if ($bs -ne 0) { Invoke-Psql 'postgres' "DROP DATABASE IF EXISTS `"$Name`" WITH (FORCE)" | Out-Null; throw 'bootstrap.sql failed; database dropped again.' }
        $prev = $env:HL_DB_NAME; $env:HL_DB_NAME = $Name
        try { & (Join-Path $PSScriptRoot 'migrate.ps1') | Out-Null; $mg = $LASTEXITCODE } finally { if ($prev) { $env:HL_DB_NAME = $prev } else { Remove-Item Env:HL_DB_NAME -ErrorAction SilentlyContinue } }
        if ($mg) { throw "migrations failed for $Name (database kept for inspection)." }
        Write-Host "created $Name (bootstrap + migrations applied)"
    }
    'drop' {
        Assert-DisposableDb $Name
        Invoke-Psql 'postgres' "DROP DATABASE IF EXISTS `"$Name`" WITH (FORCE)" | Out-Null
        Write-Host "dropped $Name"
    }
    'list' { Get-HabitLoopDatabases | ForEach-Object { Write-Host $_ } }
    'counts' {
        $targets = if ($Name) { @($Name) } else { Get-HabitLoopDatabases }
        foreach ($d in $targets) {
            if ($d -ne 'habitloop') { Assert-DisposableDb $d }
            $q = "SELECT (SELECT count(*) FROM users.tenants), (SELECT count(*) FROM users.users), (SELECT count(*) FROM activity.habits), " +
                 "(SELECT count(*) FROM challenge.challenges), (SELECT count(*) FROM integration.connections), " +
                 "(SELECT count(*) FROM activity.outbox)+(SELECT count(*) FROM challenge.outbox)+(SELECT count(*) FROM integration.outbox)"
            try { $r = (Invoke-Psql $d $q) -split '\|' ; '{0,-26} tenants={1} users={2} habits={3} challenges={4} connections={5} outbox={6}' -f $d, $r[0], $r[1], $r[2], $r[3], $r[4], $r[5] }
            catch { '{0,-26} (not migrated / unreadable)' -f $d }
        }
    }
    'prune' {
        $idle = @(Invoke-Psql 'postgres' ("SELECT d.datname FROM pg_database d WHERE d.datname ~ '^habitloop_(test|native|clean)(_[a-z0-9]{1,16})?$' " +
            "AND NOT EXISTS (SELECT 1 FROM pg_stat_activity a WHERE a.datname = d.datname) ORDER BY 1"))
        if (-not $idle.Count) { Write-Host 'nothing to prune (no idle disposable databases)'; return }
        foreach ($d in $idle) {
            Assert-DisposableDb $d
            if ($Apply) { Invoke-Psql 'postgres' "DROP DATABASE IF EXISTS `"$d`" WITH (FORCE)" | Out-Null; Write-Host "dropped $d" } else { Write-Host "would drop $d" }
        }
        if (-not $Apply) { Write-Host 'dry run: nothing dropped (add -Apply)' }
    }
}
