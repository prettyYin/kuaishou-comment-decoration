@echo off
chcp 65001 >nul
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_local.ps1" %*
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [错误] 启动过程中发生异常，请查看上方报错信息。
    pause
    exit /b %ERRORLEVEL%
)
echo.
pause
