<#
.SYNOPSIS
    Puts a "Solid Engine (folder copy)" shortcut with the app logo on the desktop. Run again if the
    folder moves. The installed app's own shortcut is named "Solid Engine", so neither replaces the other.
.EXAMPLE
    .\create-shortcut.ps1
#>
param(
    [string]$Folder = [Environment]::GetFolderPath("Desktop")
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$LinkPath = Join-Path $Folder "Solid Engine (folder copy).lnk"

$Link = (New-Object -ComObject WScript.Shell).CreateShortcut($LinkPath)
$Link.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$Link.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$RootDir\start.ps1`" -AppMode"
$Link.WorkingDirectory = $RootDir
$Link.IconLocation = "$RootDir\frontend\public\logo.ico,0"
$Link.Description = "Start Solid Engine"
$Link.Save()

Write-Host "Shortcut created: $LinkPath" -ForegroundColor Green
