<#
.SYNOPSIS  Start/stop/status the six HabitLoop FastAPI services natively (127.0.0.1 only).
.EXAMPLE   .\scripts\dev\services.ps1 start [-Only user]   |  stop  |  status
Stops only processes recorded in our pid files whose command line still matches the service.
#>
param([Parameter(Mandatory)][ValidateSet('start', 'stop', 'status')][string]$Action, [string]$Only)
. (Join-Path $PSScriptRoot '_common.ps1')
Assert-Tool $Python 'Create the venv first (uv sync --all-packages).'
$names = if ($Only) { @($Only) } else { @($Services.Keys) }
foreach ($n in $names) { if (-not $Services.Contains($n)) { throw "Unknown service '$n'" } }

function Marker([string]$n) { "hl_$n.main:create_app" }

switch ($Action) {
    'start' {
        Enter-CleanLocalEnv
        $e = Read-LocalEnv
        # Local ES256 signing keys live outside the repository (generated once, never printed).
        & $Python (Join-Path $PSScriptRoot 'gen_jwt_keys.py') | Out-Null
        & $Python (Join-Path $PSScriptRoot 'gen_partner_key.py') | Out-Null  # Integration: signing-secret derivation key (never printed)
        $KeyDir = Split-Path $Secrets
        foreach ($n in $names) {
            $port = $Services[$n]
            if (Get-OwnedProcess "svc-$n" (Marker $n)) { Write-Host "$n already running on :$port"; continue }
            if (-not (Test-PortFree $port)) { Write-Warning "$n : port $port is in use by another program; skipped"; continue }
            Remove-Item Env:HL_ACTIVITY_URL, Env:HL_ANALYTICS_URL, Env:HL_USER_URL, Env:HL_DB_URL, Env:HL_DYNAMODB_ENDPOINT, Env:HL_JWT_PRIVATE_KEY_FILE, Env:HL_JWT_PUBLIC_KEY_FILE, Env:HL_PARTNER_MASTER_KEY_FILE -ErrorAction SilentlyContinue
            $env:HL_JWT_PUBLIC_KEY_FILE = Join-Path $KeyDir 'jwt-public.pem'
            if ($n -eq 'user') { $env:HL_JWT_PRIVATE_KEY_FILE = Join-Path $KeyDir 'jwt-private.pem' }
            if ($Schemas.Contains($n) -and $e.ContainsKey("HL_PW_SVC_$($n.ToUpper())")) {
                $env:HL_DB_URL = "postgresql+psycopg://svc_${n}:$($e["HL_PW_SVC_$($n.ToUpper())"])@127.0.0.1:$PgPort/$DbName"
            }
            if ($n -eq 'challenge') {  # explicit local endpoints of the services it calls on the caller's behalf
                $env:HL_ACTIVITY_URL = "http://127.0.0.1:$($Services['activity'])"
                $env:HL_USER_URL = "http://127.0.0.1:$($Services['user'])"
            }
            if ($n -eq 'integration') {
                $env:HL_ACTIVITY_URL = "http://127.0.0.1:$($Services['activity'])"
                $env:HL_PARTNER_MASTER_KEY_FILE = Join-Path $KeyDir 'partner-master.key'
            }
            if ($n -eq 'recommendation') {  # explicit local endpoints of the two services it calls on the caller's behalf
                $env:HL_ACTIVITY_URL = "http://127.0.0.1:$($Services['activity'])"
                $env:HL_ANALYTICS_URL = "http://127.0.0.1:$($Services['analytics'])"
            }
            if ($n -eq 'analytics') { $env:HL_DYNAMODB_ENDPOINT = "http://127.0.0.1:$MotoPort" }
            $p = Start-Process -FilePath $Python -ArgumentList @('-m', 'uvicorn', (Marker $n), '--factory', '--host', '127.0.0.1', '--port', $port) `
                -WorkingDirectory $Repo -WindowStyle Hidden -PassThru `
                -RedirectStandardOutput (Join-Path $LogDir "svc-$n.out.log") -RedirectStandardError (Join-Path $LogDir "svc-$n.err.log")
            Set-Content (Get-PidFile "svc-$n") $p.Id
            Write-Host "started $n on http://127.0.0.1:$port (pid $($p.Id))"
        }
    }
    'stop' {
        foreach ($n in $names) {
            $p = Get-OwnedProcess "svc-$n" (Marker $n)
            if ($p) { & taskkill.exe /PID $p.Id /T /F *> $null; Remove-Item (Get-PidFile "svc-$n") -Force; Write-Host "stopped $n" } else { Write-Host "$n not running" }
        }
    }
    'status' {
        foreach ($n in $names) {
            $p = Get-OwnedProcess "svc-$n" (Marker $n)
            '{0,-15} :{1}  {2}' -f $n, $Services[$n], $(if ($p) { "running (pid $($p.Id))" } else { 'stopped' })
        }
    }
}
