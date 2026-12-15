# Serves the built frontend (frontend/dist) on 0.0.0.0:5173 via `vite preview`,
# proxying /api to the backend on 127.0.0.1:8000. Auto-restarts on crash.
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not $NodeExe) { throw 'node.exe not found' }
$env:PATH = (Split-Path $NodeExe -Parent) + ';' + $env:PATH
Set-Location $FrontendDir
$vite = Join-Path $FrontendDir 'node_modules\vite\bin\vite.js'
$log = Join-Path $LogDir 'frontend.log'
while ($true) {
    Add-Content -Path $log -Value ("[{0}] starting frontend" -f (Get-Date -Format s)) -Encoding utf8
    & $NodeExe $vite preview --host 0.0.0.0 --port 5173 --strictPort *>> $log
    Add-Content -Path $log -Value ("[{0}] frontend exited (code {1}), restarting in 5s" -f (Get-Date -Format s), $LASTEXITCODE) -Encoding utf8
    Start-Sleep -Seconds 5
}
