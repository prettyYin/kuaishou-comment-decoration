# Shared paths for HongMai Studio Windows deployment scripts
$ErrorActionPreference = 'Continue'
$AppRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$BackendDir = Join-Path $AppRoot 'backend'
$FrontendDir = Join-Path $AppRoot 'frontend'
$LogDir = Join-Path $AppRoot 'logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Find-Exe([string[]]$candidates, [string]$name) {
    foreach ($c in $candidates) { if ($c -and (Test-Path $c)) { return $c } }
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

$UvExe = Find-Exe @(
    (Join-Path $env:USERPROFILE '.local\bin\uv.exe'),
    'C:\Users\Administrator\.local\bin\uv.exe',
    (Join-Path $AppRoot '..\tools\uv\uv.exe')
) 'uv'

$NodeDir = Join-Path (Split-Path $AppRoot -Parent) 'tools\node'
$NodeExe = Find-Exe @((Join-Path $NodeDir 'node.exe')) 'node'

$BackendTaskName = 'HongMaiStudio-Backend'
$FrontendTaskName = 'HongMaiStudio-Frontend'
