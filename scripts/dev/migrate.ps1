<#
.SYNOPSIS  Apply Alembic migrations for the five PostgreSQL-backed services (connects as the migrator role).
.EXAMPLE   .\scripts\dev\migrate.ps1              # all services
           .\scripts\dev\migrate.ps1 -Service user
#>
param([ValidateSet('all', 'user', 'activity', 'challenge', 'integration', 'recommendation')][string]$Service = 'all', [string]$Downgrade = '')  # -Downgrade <revision> (with -Service): development use only
. (Join-Path $PSScriptRoot '_common.ps1')
Assert-Tool $Python 'Create the venv first: uv sync --all-packages (see docs/LOCAL_DEVELOPMENT.md).'
Enter-CleanLocalEnv
$e = Read-LocalEnv
if (-not $e.ContainsKey('HL_PW_MIGRATOR')) { throw 'No local credentials: run scripts\dev\pg.ps1 init first.' }
$env:HL_MIGRATOR_DB_URL = "postgresql+psycopg://migrator:$($e['HL_PW_MIGRATOR'])@127.0.0.1:$PgPort/$DbName"
Push-Location $Repo
try {
    foreach ($s in $Schemas.Keys) {
        if ($Service -ne 'all' -and $Service -ne $s) { continue }
        if ($Downgrade) {
            if ($Service -eq 'all') { throw '-Downgrade needs an explicit -Service' }
            Write-Host "alembic downgrade $Downgrade -> $s"
            & $Python -m alembic -c "services\$s\alembic.ini" downgrade $Downgrade
            if ($LASTEXITCODE -ne 0) { throw "downgrade failed for $s" }
            continue
        }
        Write-Host "alembic upgrade head -> $s ($($Schemas[$s]))"
        & $Python -m alembic -c "services\$s\alembic.ini" upgrade head
        if ($LASTEXITCODE -ne 0) { throw "migration failed for $s" }
    }
}
finally { Pop-Location }
