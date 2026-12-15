# Restarts backend + frontend via their scheduled tasks.
. (Join-Path $PSScriptRoot 'common.ps1')
& (Join-Path $PSScriptRoot 'stop-all.ps1') | Out-Null
Start-ScheduledTask -TaskName $BackendTaskName
Start-Sleep -Seconds 3
Start-ScheduledTask -TaskName $FrontendTaskName
Write-Output 'RESTARTED'
