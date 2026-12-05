<#
  Create desktop shortcuts for one-click start and stop.
  Usage: powershell -ExecutionPolicy Bypass -File scripts\install-shortcuts.ps1
#>
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Desktop = [Environment]::GetFolderPath('Desktop')
$Shell = New-Object -ComObject WScript.Shell

function New-Shortcut([string]$Name, [string]$Target, [string]$Desc, [string]$Icon) {
    $path = Join-Path $Desktop $Name
    $sc = $Shell.CreateShortcut($path)
    $sc.TargetPath = $Target
    $sc.WorkingDirectory = $Root
    $sc.Description = $Desc
    if ($Icon) { $sc.IconLocation = $Icon }
    $sc.Save()
    Write-Host ("created: " + $path) -ForegroundColor Green
}

$icon = "$env:SystemRoot\System32\shell32.dll,13"
New-Shortcut 'CropGuard Start.lnk' (Join-Path $Root 'start-all.cmd') 'Start CropGuard (frontend + API + Spark self-check)' $icon
New-Shortcut 'CropGuard Stop.lnk'  (Join-Path $Root 'stop.cmd')      'Stop CropGuard service' "$env:SystemRoot\System32\shell32.dll,27"
