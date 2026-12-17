# Claude Code Discord presence: start at sign-in (Windows).
#
# What this does, and nothing else:
#   1. Puts one shortcut, "Claude Code Presence.lnk", in your Startup folder.
#      It runs pythonw.exe on presence.py (pythonw shows no console window).
#   2. Starts presence.py now, the same way.
#
# It does not touch the registry, Task Scheduler, services or Claude Code.
# To undo: run uninstall-autostart.ps1.
#
# Run it from this folder:
#   powershell -ExecutionPolicy Bypass -File .\install-autostart.ps1
#
# Windows PowerShell 5.1 syntax.

$ErrorActionPreference = 'Stop'

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here 'presence.py'
if (-not (Test-Path -LiteralPath $script)) {
    Write-Host 'presence.py was not found next to this script. Nothing installed.'
    exit 1
}

# Find pythonw.exe (the windowless Python that ships beside python.exe).
$pythonw = $null
$found = Get-Command 'pythonw.exe' -ErrorAction SilentlyContinue
if ($found) {
    $pythonw = $found.Path
}
if (-not $pythonw) {
    $python = Get-Command 'python.exe' -ErrorAction SilentlyContinue
    if ($python) {
        $candidate = Join-Path (Split-Path -Parent $python.Path) 'pythonw.exe'
        if (Test-Path -LiteralPath $candidate) {
            $pythonw = $candidate
        }
    }
}
if (-not $pythonw) {
    Write-Host 'pythonw.exe was not found. Install Python 3 from python.org, then run this again.'
    exit 1
}

# Runtime folder (same rule as presence.py).
$dataDir = $env:CLAUDE_PRESENCE_HOME
if (-not $dataDir) {
    $dataDir = Join-Path $env:USERPROFILE '.claude-presence'
}
$configPath = Join-Path $dataDir 'config.json'
$lockPath = Join-Path $dataDir 'presence.lock'

# Without a Discord application id the tool exits straight away, so stop here.
$clientId = $null
if (Test-Path -LiteralPath $configPath) {
    try {
        $config = Get-Content -Raw -LiteralPath $configPath | ConvertFrom-Json
        $clientId = [string]$config.client_id
    } catch {
        $clientId = $null
    }
}
if (-not $clientId -or ($clientId -notmatch '^[0-9]+$')) {
    Write-Host "client_id is not set in $configPath."
    Write-Host 'Run "python presence.py init" first (see README.md), then run this again. Nothing installed.'
    exit 1
}

# 1. The Startup shortcut.
$startup = [Environment]::GetFolderPath('Startup')
$shortcutPath = Join-Path $startup 'Claude Code Presence.lnk'
$arguments = '"' + $script + '" run'

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = $arguments
$shortcut.WorkingDirectory = $here
$shortcut.WindowStyle = 7
$shortcut.Description = 'Claude Code Discord presence (local only)'
$shortcut.Save()
Write-Host "Startup shortcut written: $shortcutPath"

# 2. Start it now. If a copy is already running, the new one sees the lock
#    file and exits by itself.
Start-Process -FilePath $pythonw -ArgumentList $arguments -WorkingDirectory $here
Start-Sleep -Seconds 3

$running = $null
if (Test-Path -LiteralPath $lockPath) {
    try {
        $running = Get-Content -Raw -LiteralPath $lockPath | ConvertFrom-Json
    } catch {
        $running = $null
    }
}
if ($running -and $running.pid) {
    Write-Host ('Running now, pid ' + $running.pid + '.')
} else {
    Write-Host 'Started, but no lock file yet. Check presence.log in the runtime folder:'
    Write-Host "  $dataDir"
}
Write-Host 'To check it:  python presence.py status'
Write-Host 'To stop and remove it:  powershell -ExecutionPolicy Bypass -File .\uninstall-autostart.ps1'
