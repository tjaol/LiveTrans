# LiveTrans autostart: puts a shortcut in the current user's Startup folder that runs the
# server windowless (pythonw) at logon. No admin rights, no registry, no scheduled task.
#   autostart.ps1          install and start now
#   autostart.ps1 -Remove  remove (does not stop a running server)
param([switch]$Remove)
$ErrorActionPreference = 'Stop'

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyw = Join-Path $here '.venv\Scripts\pythonw.exe'
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'LiveTrans Server.lnk'

if ($Remove) {
    if (Test-Path $lnk) { Remove-Item $lnk; Write-Host "Removed: $lnk" }
    else { Write-Host 'Autostart was not installed.' }
    Write-Host 'A server that is already running keeps running until logoff (or end pythonw.exe in Task Manager).'
    exit 0
}

if (-not (Test-Path $pyw)) {
    Write-Host 'Virtual environment not found. Run start.bat once first, then run this again.'
    exit 1
}

$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = '-m livetrans'
$s.WorkingDirectory = $here
$s.WindowStyle = 7
$s.Description = 'LiveTrans local translation server'
$s.Save()
Write-Host "Installed: $lnk"

# Start now as well (the server exits by itself if one is already running).
Start-Process -FilePath $pyw -ArgumentList '-m', 'livetrans' -WorkingDirectory $here -WindowStyle Hidden
Write-Host 'Server started in the background. Log: %APPDATA%\LiveTrans\server.log'
