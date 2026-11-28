<#
.SYNOPSIS  Local stand-in for the future EventBridge-scheduled occurrence job (Activity Service).
.EXAMPLE   .\scripts\dev\scheduler.ps1 once            # one idempotent run: generate occurrences, close overdue ones
           .\scripts\dev\scheduler.ps1 start [-Interval 60]   # repeat in the background
           .\scripts\dev\scheduler.ps1 stop | status
Runs `python -m hl_activity.maintenance` as the dedicated svc_scheduler role (no AWS, executes only the three maintenance functions).
Stops only the process recorded in our pid file whose command line still matches.
#>
param([Parameter(Mandatory)][ValidateSet('once', 'start', 'stop', 'status')][string]$Action, [int]$Interval = 60)
. (Join-Path $PSScriptRoot '_common.ps1')
Use-StackDatabase
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
$marker = 'hl_activity.maintenance'

function Set-ActivityEnv {
    Enter-CleanLocalEnv
    $e = Read-LocalEnv
    if (-not $e.ContainsKey('HL_PW_SVC_SCHEDULER')) { throw 'HL_PW_SVC_SCHEDULER missing; run pg.ps1 init first.' }
    $env:HL_SCHEDULER_DB_URL = "postgresql+psycopg://svc_scheduler:$($e['HL_PW_SVC_SCHEDULER'])@127.0.0.1:$PgPort/$DbName"
}

switch ($Action) {
    'once' {
        Set-ActivityEnv
        Push-Location $Repo
        try { & $Python -m hl_activity.maintenance --once; exit $LASTEXITCODE } finally { Pop-Location }
    }
    'start' {
        if (Get-OwnedProcess 'scheduler' $marker) { Write-Host 'scheduler already running'; break }
        Set-ActivityEnv
        $p = Start-Process -FilePath $Python -ArgumentList @('-m', $marker, '--loop', $Interval) `
            -WorkingDirectory $Repo -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $LogDir 'scheduler.out.log') -RedirectStandardError (Join-Path $LogDir 'scheduler.err.log')
        Set-Content (Get-PidFile 'scheduler') $p.Id
        Write-Host "scheduler started (pid $($p.Id), every ${Interval}s)"
    }
    'stop' {
        $p = Get-OwnedProcess 'scheduler' $marker
        if ($p) { & taskkill.exe /PID $p.Id /T /F *> $null; Remove-Item (Get-PidFile 'scheduler') -Force; Write-Host 'scheduler stopped' } else { Write-Host 'scheduler not running' }
    }
    'status' {
        $p = Get-OwnedProcess 'scheduler' $marker
        'scheduler      ' + $(if ($p) { "running (pid $($p.Id))" } else { 'stopped' })
    }
}
