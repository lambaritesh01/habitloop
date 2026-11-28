<#
.SYNOPSIS  Start/stop/inspect the complete native HabitLoop stack (Phase 4): PostgreSQL, emulator, six services,
           event pipeline, occurrence scheduler and the built SvelteKit frontend. Local only; no AWS, no containers.
.EXAMPLE   .\scripts\dev\stack.ps1 up            # build output must exist: .\scripts\dev\frontend.ps1 build
           .\scripts\dev\stack.ps1 status
           .\scripts\dev\stack.ps1 down          # stops frontend, scheduler, event loops, services, emulator
           .\scripts\dev\stack.ps1 down -StopDatabase   # ... and PostgreSQL as well
Each component is started/stopped through its own script, which tracks pid files and only ever stops a process whose
command line still matches what it started. This script never kills processes by name.
Frontend: http://127.0.0.1:3000 (ORIGIN is set to that exact origin for SvelteKit's CSRF check).
#>
param([Parameter(Mandatory)][ValidateSet('up', 'down', 'status')][string]$Action, [switch]$StopDatabase, [switch]$Native, [switch]$DropNative, [double]$EventInterval = 1, [int]$SchedulerInterval = 30)
# -Native binds EVERY component (services, event loops, scheduler, seeding) to the disposable database habitloop_native, so the
# native HTTP suites never write into the demonstration database. -DropNative (with down) drops that disposable database.
if ($Native) { $env:HL_DB_NAME = 'habitloop_native' }
. (Join-Path $PSScriptRoot '_common.ps1')
$StackDbFile = Join-Path $RunDir 'stack.db'

function Invoke-Part([string]$Script, [hashtable]$Params) {
    $global:LASTEXITCODE = 0   # StrictMode: the variable does not exist until a native command has run
    # Named-parameter splat (an array splat would bind positionally). Child servers start detached.
    & (Join-Path $PSScriptRoot $Script) @Params
    if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "$Script failed ($LASTEXITCODE)" }
}

switch ($Action) {
    'up' {
        $running = if (Test-Path $StackDbFile) { (Get-Content $StackDbFile -Raw).Trim() } else { '' }
        if ($running -and $running -ne $DbName -and (Get-OwnedProcess 'frontend' @('vite', 'build'))) { throw "A stack is already running against database '$running'; stop it first (stack.ps1 down)." }
        Invoke-Part 'pg.ps1' @{ Action = 'start' }
        if ($DbName -ne 'habitloop') { & (Join-Path $PSScriptRoot 'testdb.ps1') create -Name $DbName }
        Set-Content $StackDbFile $DbName
        Invoke-Part 'emulators.ps1' @{ Action = 'start' }
        Invoke-Part 'analytics.ps1' @{ Action = 'init' }
        Invoke-Part 'services.ps1' @{ Action = 'start' }
        Start-Sleep -Seconds 6
        Invoke-Part 'events.ps1' @{ Action = 'start'; Interval = $EventInterval }
        Invoke-Part 'scheduler.ps1' @{ Action = 'start'; Interval = $SchedulerInterval }
        Invoke-Part 'frontend.ps1' @{ Action = 'start' }
        Start-Sleep -Seconds 2
        & (Join-Path $PSScriptRoot 'health.ps1')
    }
    'down' {
        Invoke-Part 'frontend.ps1' @{ Action = 'stop' }
        Invoke-Part 'scheduler.ps1' @{ Action = 'stop' }
        Invoke-Part 'events.ps1' @{ Action = 'stop' }
        Invoke-Part 'services.ps1' @{ Action = 'stop' }
        Invoke-Part 'emulators.ps1' @{ Action = 'stop' }
        Remove-Item $StackDbFile -Force -ErrorAction SilentlyContinue
        if ($DropNative) { & (Join-Path $PSScriptRoot 'testdb.ps1') drop -Name 'habitloop_native' }
        if ($StopDatabase) { Invoke-Part 'pg.ps1' @{ Action = 'stop' } }
    }
    'status' {
        if (Test-Path $StackDbFile) { Write-Host "stack database: $((Get-Content $StackDbFile -Raw).Trim())" }
        & (Join-Path $PSScriptRoot 'pg.ps1') status
        & (Join-Path $PSScriptRoot 'emulators.ps1') status
        & (Join-Path $PSScriptRoot 'services.ps1') status
        & (Join-Path $PSScriptRoot 'events.ps1') status
        & (Join-Path $PSScriptRoot 'scheduler.ps1') status
        $p = Get-OwnedProcess 'frontend' @('vite', 'build')
        '{0,-15} :3000  {1}' -f 'frontend', $(if ($p) { "running (pid $($p.Id))" } else { 'stopped' })
    }
}
