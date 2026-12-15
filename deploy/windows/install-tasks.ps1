# Registers boot-time scheduled tasks for backend and frontend, opens firewall ports, and starts them.
. (Join-Path $PSScriptRoot 'common.ps1')
$ps = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$env:USERNAME" -LogonType S4U -RunLevel Highest
$trigger = New-ScheduledTaskTrigger -AtStartup

foreach ($pair in @(@($BackendTaskName, 'start-backend.ps1'), @($FrontendTaskName, 'start-frontend.ps1'))) {
    $name = $pair[0]
    $script = Join-Path $PSScriptRoot $pair[1]
    $action = New-ScheduledTaskAction -Execute $ps `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`"" `
        -WorkingDirectory $AppRoot
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Force | Out-Null
    Write-Output "TASK_REGISTERED $name"
}

foreach ($p in 8000, 5173) {
    $rule = "HongMaiStudio-$p"
    if (-not (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $rule -Direction Inbound -Protocol TCP -LocalPort $p -Action Allow | Out-Null
    }
    Write-Output "FIREWALL_OK $p"
}

& (Join-Path $PSScriptRoot 'restart-all.ps1')
