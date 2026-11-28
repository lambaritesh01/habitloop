<#
.SYNOPSIS  Query liveness/readiness of every service. Exit code 1 if any is not ready.
.EXAMPLE   .\scripts\dev\health.ps1
#>
. (Join-Path $PSScriptRoot '_common.ps1')
$bad = 0
foreach ($n in $Services.Keys) {
    $base = "http://127.0.0.1:$($Services[$n])/api/$n/health"
    $live = $null; $ready = $null
    try { $live = (Invoke-WebRequest -UseBasicParsing -Uri "$base/live" -TimeoutSec 4).StatusCode } catch { $live = 'down' }
    try { $ready = (Invoke-WebRequest -UseBasicParsing -Uri "$base/ready" -TimeoutSec 6).StatusCode }
    catch { $ready = if ($_.Exception.Response) { [int]$_.Exception.Response.StatusCode } else { 'down' } }
    if ($ready -ne 200) { $bad++ }
    '{0,-15} :{1}  live={2,-5} ready={3}' -f $n, $Services[$n], $live, $ready
}
exit ([int]($bad -gt 0))
