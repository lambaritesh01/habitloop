<#
.SYNOPSIS  Local AWS emulation foundation: moto server (DynamoDB/SQS/...) on 127.0.0.1 only.
.EXAMPLE   .\scripts\dev\emulators.ps1 start | stop | status
The planned local event-bus (EventBridge emulator) arrives with the event pipeline phase.
#>
param([Parameter(Mandatory)][ValidateSet('start', 'stop', 'status')][string]$Action)
. (Join-Path $PSScriptRoot '_common.ps1')
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
$marker = 'moto.server'
switch ($Action) {
    'start' {
        if (Get-OwnedProcess 'moto' $marker) { Write-Host "moto already running on :$MotoPort"; return }
        if (-not (Test-PortFree $MotoPort)) { throw "Port $MotoPort is in use by another program." }
        Enter-CleanLocalEnv
        $p = Start-Process -FilePath $Python -ArgumentList @('-m', 'moto.server', '-H', '127.0.0.1', '-p', $MotoPort) `
            -WorkingDirectory $Repo -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $LogDir 'moto.out.log') -RedirectStandardError (Join-Path $LogDir 'moto.err.log')
        Set-Content (Get-PidFile 'moto') $p.Id
        Write-Host "started moto on http://127.0.0.1:$MotoPort (pid $($p.Id))"
    }
    'stop' {
        $p = Get-OwnedProcess 'moto' $marker
        if ($p) { & taskkill.exe /PID $p.Id /T /F *> $null; Remove-Item (Get-PidFile 'moto') -Force; Write-Host 'stopped moto' } else { Write-Host 'moto not running' }
    }
    'status' {
        $p = Get-OwnedProcess 'moto' $marker
        if ($p) { "moto :$MotoPort running (pid $($p.Id))" } else { "moto :$MotoPort stopped" }
    }
}
