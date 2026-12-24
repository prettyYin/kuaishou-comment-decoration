param([switch]$Stop, [switch]$NoBrowser, [switch]$UseBuiltFrontend)
$ErrorActionPreference = 'Stop'
$backend = Join-Path $PSScriptRoot 'backend'
$frontend = Join-Path $PSScriptRoot 'frontend'
$state = Join-Path $backend 'data\clip-lab'
$origin = 'http://127.0.0.1:15173'
$entry = "$origin/clip-lab/sources"
$env:PYTHONUTF8 = '1'

function Test-ClipService {
    try {
        $response = Invoke-RestMethod -Uri "$origin/__clip_lab" -TimeoutSec 2
        return ($response.name -eq 'hongmai-clip-lab' -and $response.worker -eq $true)
    } catch { return $false }
}

if ($Stop) {
    if (Test-ClipService) {
        New-Item -ItemType File -Path (Join-Path $state 'stop-request') -Force | Out-Null
        for ($i = 0; $i -lt 40; $i++) {
            Start-Sleep -Milliseconds 500
            if (-not (Test-Path -LiteralPath (Join-Path $state 'stop-request'))) { break }
        }
        if ((Test-ClipService) -or (Test-Path -LiteralPath (Join-Path $state 'stop-request'))) {
            throw 'Shutdown is still in progress. Wait for the current job to finish before restarting.'
        }
    }
    Write-Host 'Clip lab stopped.'
    exit 0
}

if (-not (Test-ClipService)) {
    if ([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port -contains 15173) {
        throw 'Port 15173 is in use. No services were changed.'
    }
    foreach ($bin in @('E:\Environment\Nodejs', 'E:\Environment\ffmpeg\bin', 'E:\Environment\Python312\Scripts')) {
        if (Test-Path -LiteralPath $bin) { $env:Path += ";$bin" }
    }
    foreach ($program in @('ffmpeg.exe', 'ffprobe.exe', 'uv.exe', 'node.exe', 'npm.cmd')) {
        if (-not (Get-Command $program -ErrorAction SilentlyContinue)) { throw "Missing $program on PATH" }
    }
    New-Item -ItemType Directory -Path $state -Force | Out-Null
    Push-Location $backend
    try {
        & uv.exe sync --frozen --group voice --python 3.12
        if ($LASTEXITCODE -ne 0) { throw 'Backend setup failed.' }
    } finally { Pop-Location }
    if (-not $UseBuiltFrontend -or -not (Test-Path -LiteralPath (Join-Path $frontend 'dist\index.html'))) {
        Push-Location $frontend
        try {
            $env:VITE_API_BASE = '/'
            if (-not (Test-Path -LiteralPath 'node_modules\vite\bin\vite.js')) {
                & npm.cmd ci --no-audit --no-fund
                if ($LASTEXITCODE -ne 0) { throw 'Frontend setup failed.' }
            }
            & npm.cmd run build
            if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' }
        } finally { Pop-Location }
    }
    $process = Start-Process -FilePath (Join-Path $backend '.venv\Scripts\python.exe') -ArgumentList '-u', 'clip_local.py' -WorkingDirectory $backend -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $state 'server.log') -RedirectStandardError (Join-Path $state 'server-err.log')
    for ($i = 0; $i -lt 45; $i++) {
        Start-Sleep -Milliseconds 600
        if ($process.HasExited -or (Test-ClipService)) { break }
    }
    if (-not (Test-ClipService)) { throw "Startup failed. Check $state\server-err.log and worker.log" }
}
Write-Host "Clip lab ready at $entry"
Write-Host "Initial local login in $state\login.txt"
if (-not $NoBrowser) { Start-Process -FilePath $entry }
