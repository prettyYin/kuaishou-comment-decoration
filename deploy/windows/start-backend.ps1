# Starts the FastAPI backend on 0.0.0.0:8000 and auto-restarts it if it crashes.
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not $UvExe) { throw 'uv.exe not found' }
$env:PYTHONIOENCODING = 'utf-8'
$env:UV_INDEX_URL = 'https://mirrors.aliyun.com/pypi/simple/'
Set-Location $BackendDir
$log = Join-Path $LogDir 'backend.log'
while ($true) {
    Add-Content -Path $log -Value ("[{0}] starting backend" -f (Get-Date -Format s)) -Encoding utf8
    & $UvExe run --no-sync --python 3.12 uvicorn app.main:app --host 0.0.0.0 --port 8000 *>> $log
    Add-Content -Path $log -Value ("[{0}] backend exited (code {1}), restarting in 5s" -f (Get-Date -Format s), $LASTEXITCODE) -Encoding utf8
    Start-Sleep -Seconds 5
}
