<#
.SYNOPSIS  Local event pipeline (no AWS): Integration relay + Lambda handler, Activity relay, Challenge worker, Challenge relay, Analytics consumer.
.EXAMPLE   .\scripts\dev\events.ps1 once             # run each stage once, in dependency order
           .\scripts\dev\events.ps1 start [-Interval 2]    # all loops in the background
           .\scripts\dev\events.ps1 stop | status
Stages (each a separate process with its own narrow database role or emulator credential; none uses a token):
  integration-relay  hl_integration.relay  svc_relay -> LOCAL Lambda transport -> the real handler (svc_integration_worker)
  relay              hl_activity.relay     svc_relay -> Challenge inbox (+ delivery watermark) [+ analytics queue when the emulator runs]
  worker             hl_challenge.worker   svc_challenge_worker -> progress ledger, finalisation
  challenge-relay    hl_challenge.relay    svc_relay -> JSON-lines file [+ analytics queue when the emulator runs]
  analytics-consumer hl_analytics.consumer queue -> DynamoDB projection (emulator only; skipped when moto is not running)
The analytics queue is used ONLY while the local emulator (emulators.ps1 start) is running, so the earlier pipeline works without it.
Delivery is LOCAL at-least-once; it says nothing about EventBridge/SQS/Lambda/DynamoDB in AWS.
Stops only processes recorded in our pid files whose command line still matches.
#>
param([Parameter(Mandatory)][ValidateSet('once', 'start', 'stop', 'status')][string]$Action, [double]$Interval = 2)
. (Join-Path $PSScriptRoot '_common.ps1')
Use-StackDatabase
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
$parts = [ordered]@{ 'integration-relay' = 'hl_integration.relay'; relay = 'hl_activity.relay'; worker = 'hl_challenge.worker'; 'challenge-relay' = 'hl_challenge.relay'; 'analytics-consumer' = 'hl_analytics.consumer' }

function Set-EventEnv {
    Enter-CleanLocalEnv
    $e = Read-LocalEnv
    foreach ($k in 'HL_PW_SVC_RELAY', 'HL_PW_SVC_CHALLENGE_WORKER', 'HL_PW_SVC_INTEGRATION_WORKER') { if (-not $e.ContainsKey($k)) { throw "$k missing; run pg.ps1 init first." } }
    $env:HL_RELAY_DB_URL = "postgresql+psycopg://svc_relay:$($e['HL_PW_SVC_RELAY'])@127.0.0.1:$PgPort/$DbName"
    $env:HL_WORKER_DB_URL = "postgresql+psycopg://svc_challenge_worker:$($e['HL_PW_SVC_CHALLENGE_WORKER'])@127.0.0.1:$PgPort/$DbName"
    $env:HL_INTEGRATION_WORKER_DB_URL = "postgresql+psycopg://svc_integration_worker:$($e['HL_PW_SVC_INTEGRATION_WORKER'])@127.0.0.1:$PgPort/$DbName"
    $eventsDir = Join-Path $Runtime 'events'
    if (-not (Test-Path $eventsDir)) { New-Item -ItemType Directory -Path $eventsDir -Force | Out-Null }
    $env:HL_CHALLENGE_EVENTS_FILE = Join-Path $eventsDir 'challenge-events.jsonl'
    $script:UseAnalytics = [bool](Get-OwnedProcess 'moto' 'moto.server')
    if ($script:UseAnalytics) {
        $env:HL_DYNAMODB_ENDPOINT = "http://127.0.0.1:$MotoPort"
        $env:HL_SQS_ENDPOINT = "http://127.0.0.1:$MotoPort"
        $env:HL_ANALYTICS_QUEUE_URL = "http://127.0.0.1:$MotoPort/123456789012/habitloop-analytics-queue"
        $env:HL_ANALYTICS_DLQ_URL = "http://127.0.0.1:$MotoPort/123456789012/habitloop-analytics-dlq"
        & $Python -m hl_analytics.ops init | Out-Null   # idempotent: creates the local table and queues when missing
    }
}

function Stage-Enabled([string]$n) { return ($n -ne 'analytics-consumer') -or $script:UseAnalytics }

switch ($Action) {
    'once' {
        Set-EventEnv
        Push-Location $Repo
        try {
            foreach ($n in $parts.Keys) {
                if (-not (Stage-Enabled $n)) { continue }
                & $Python -m $parts[$n] --once; if ($LASTEXITCODE) { exit $LASTEXITCODE }
            }
            # a second pass lets events produced by a late stage (e.g. Challenge lifecycle events) reach the analytics queue
            if ($script:UseAnalytics) { foreach ($n in 'challenge-relay', 'analytics-consumer') { & $Python -m $parts[$n] --once; if ($LASTEXITCODE) { exit $LASTEXITCODE } } }
        }
        finally { Pop-Location }
    }
    'start' {
        Set-EventEnv
        foreach ($n in $parts.Keys) {
            if (-not (Stage-Enabled $n)) { continue }
            if (Get-OwnedProcess "events-$n" $parts[$n]) { Write-Host "$n already running"; continue }
            $p = Start-Process -FilePath $Python -ArgumentList @('-m', $parts[$n], '--loop', $Interval) -WorkingDirectory $Repo -WindowStyle Hidden -PassThru `
                -RedirectStandardOutput (Join-Path $LogDir "events-$n.out.log") -RedirectStandardError (Join-Path $LogDir "events-$n.err.log")
            Set-Content (Get-PidFile "events-$n") $p.Id
            Write-Host "$n started (pid $($p.Id), every ${Interval}s)"
        }
    }
    'stop' {
        foreach ($n in $parts.Keys) {
            $p = Get-OwnedProcess "events-$n" $parts[$n]
            if ($p) { & taskkill.exe /PID $p.Id /T /F *> $null; Remove-Item (Get-PidFile "events-$n") -Force; Write-Host "$n stopped" } else { Write-Host "$n not running" }
        }
    }
    'status' {
        foreach ($n in $parts.Keys) {
            $p = Get-OwnedProcess "events-$n" $parts[$n]
            '{0,-19} {1}' -f $n, $(if ($p) { "running (pid $($p.Id))" } else { 'stopped' })
        }
    }
}
