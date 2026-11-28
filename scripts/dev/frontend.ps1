<#
.SYNOPSIS  SvelteKit frontend workflow (native Node). node_modules lives OUTSIDE the repository (cloud-synced folders break npm).
.EXAMPLE   .\scripts\dev\frontend.ps1 install   # npm ci in the external deps dir + junction frontend\node_modules
           .\scripts\dev\frontend.ps1 dev|build|start|stop|check|lint|test|verify
Why external install: npm deletes and recreates node_modules, which would replace a junction with a real
directory inside a cloud-synced folder. So npm only ever runs in %LOCALAPPDATA%\NAGP-AWS\habitloop\frontend-deps.
#>
param([Parameter(Mandatory)][ValidateSet('install', 'dev', 'build', 'start', 'stop', 'check', 'lint', 'test', 'verify', 'native')][string]$Action)
. (Join-Path $PSScriptRoot '_common.ps1')
Use-StackDatabase   # the native suites' child scripts (seed, events, analytics) must use the database the live stack uses

$Fe = Join-Path $Repo 'frontend'
$Deps = Join-Path $Runtime 'frontend-deps'
$Node = (Get-Command node -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$Npm = (Get-Command npm.cmd -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$env:NODE_USE_SYSTEM_CA = '1'            # trust the Windows store (corporate TLS inspection); never disables verification
$env:PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = '1'
$env:npm_config_fund = 'false'; $env:npm_config_audit = 'false'
Enter-CleanLocalEnv

function Ensure-Junction {
    $nm = Join-Path $Fe 'node_modules'; $target = Join-Path $Deps 'node_modules'
    if (-not (Test-Path $target)) { throw "External node_modules missing: run '.\scripts\dev\frontend.ps1 install' first." }
    $item = Get-Item -LiteralPath $nm -ErrorAction SilentlyContinue
    if ($item -and $item.LinkType -ne 'Junction') { throw "frontend\node_modules is a real directory inside the repository; remove it, then run install." }
    if (-not $item) { New-Item -ItemType Junction -Path $nm -Target $target | Out-Null }
}

function Invoke-Npm([string[]]$NpmArgs) { Push-Location $Fe; try { & $Npm @NpmArgs; if ($LASTEXITCODE) { exit $LASTEXITCODE } } finally { Pop-Location } }

switch ($Action) {
    'install' {
        New-Item -ItemType Directory -Path $Deps -Force | Out-Null
        Copy-Item (Join-Path $Fe 'package.json'), (Join-Path $Fe 'package-lock.json') -Destination $Deps -Force
        Push-Location $Deps; try { & $Npm ci; if ($LASTEXITCODE) { exit $LASTEXITCODE } } finally { Pop-Location }
        Ensure-Junction
        Write-Host 'Frontend dependencies installed outside the repository (junction in place).'
    }
    'build' { Ensure-Junction; Invoke-Npm @('run', 'build') }
    'check' { Ensure-Junction; Invoke-Npm @('run', 'check') }
    'lint' { Ensure-Junction; Invoke-Npm @('run', 'lint') }
    'test' { Ensure-Junction; Invoke-Npm @('test') }
    'verify' { Ensure-Junction; Invoke-Npm @('run', 'verify:form-action') }
    'native' { Ensure-Junction; Invoke-Npm @('run', 'test:native') }   # needs the running stack: stack.ps1 up
    'dev' {
        Ensure-Junction
        if (Get-OwnedProcess 'frontend' @('vite', 'build')) { Write-Host 'frontend dev server already running'; return }
        if (-not (Test-PortFree 5173)) { throw 'Port 5173 is in use by another program.' }
        $p = Start-Process -FilePath $Node -ArgumentList @('node_modules/vite/bin/vite.js', 'dev', '--host', '127.0.0.1', '--port', '5173') `
            -WorkingDirectory $Fe -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $LogDir 'frontend.out.log') -RedirectStandardError (Join-Path $LogDir 'frontend.err.log')
        Set-Content (Get-PidFile 'frontend') $p.Id
        Write-Host "frontend dev server: http://127.0.0.1:5173 (pid $($p.Id))"
    }
    'start' {
        Ensure-Junction
        if (-not (Test-Path (Join-Path $Fe 'build\index.js'))) { throw "No build output: run '.\scripts\dev\frontend.ps1 build' first." }
        if (Get-OwnedProcess 'frontend' @('vite', 'build')) { Write-Host 'frontend already running'; return }
        if (-not (Test-PortFree 3000)) { throw 'Port 3000 is in use by another program.' }
        $env:HOST = '127.0.0.1'; $env:PORT = '3000'; $env:ORIGIN = 'http://127.0.0.1:3000'
        $p = Start-Process -FilePath $Node -ArgumentList @('build') -WorkingDirectory $Fe -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $LogDir 'frontend.out.log') -RedirectStandardError (Join-Path $LogDir 'frontend.err.log')
        Set-Content (Get-PidFile 'frontend') $p.Id
        Write-Host "frontend (production build): http://127.0.0.1:3000 (pid $($p.Id))"
    }
    'stop' {
        $p = Get-OwnedProcess 'frontend' @('vite', 'build')
        if ($p) { & taskkill.exe /PID $p.Id /T /F *> $null; Remove-Item (Get-PidFile 'frontend') -Force; Write-Host 'frontend stopped' } else { Write-Host 'frontend not running' }
    }
}
