# Claude Code Discord presence: remove autostart and stop the running copy (Windows).
#
# What this does, and nothing else:
#   1. Removes the "Claude Code Presence.lnk" shortcut from your Startup folder.
#   2. Stops the running copy, found by the pid written in presence.lock.
#      It never searches for processes by name. Before stopping anything it
#      checks that the pid is a Python process that started at the time the
#      lock file recorded, so a reused pid is never stopped by mistake.
#
# Your totals (state.json) and config.json are left alone.
#
#   powershell -ExecutionPolicy Bypass -File .\uninstall-autostart.ps1
#   powershell -ExecutionPolicy Bypass -File .\uninstall-autostart.ps1 -StopOnly
#
# -StopOnly stops the running copy and keeps the Startup shortcut.
#
# Windows PowerShell 5.1 syntax.

param(
    [switch]$StopOnly
)

$ErrorActionPreference = 'Stop'

# 1. The Startup shortcut.
if (-not $StopOnly) {
    $startup = [Environment]::GetFolderPath('Startup')
    $shortcutPath = Join-Path $startup 'Claude Code Presence.lnk'
    if (Test-Path -LiteralPath $shortcutPath) {
        Remove-Item -LiteralPath $shortcutPath -Force
        Write-Host "Removed the Startup shortcut: $shortcutPath"
    } else {
        Write-Host 'No Startup shortcut found.'
    }
}

# 2. The running copy.
$dataDir = $env:CLAUDE_PRESENCE_HOME
if (-not $dataDir) {
    $dataDir = Join-Path $env:USERPROFILE '.claude-presence'
}
$lockPath = Join-Path $dataDir 'presence.lock'

if (-not (Test-Path -LiteralPath $lockPath)) {
    Write-Host 'No lock file: no copy is running.'
    exit 0
}

$info = $null
try {
    $info = Get-Content -Raw -LiteralPath $lockPath | ConvertFrom-Json
} catch {
    $info = $null
}
if (-not $info -or -not $info.pid) {
    Remove-Item -LiteralPath $lockPath -Force
    Write-Host 'The lock file was unreadable. Removed it. Nothing was stopped.'
    exit 0
}

$daemonPid = [int]$info.pid
$process = Get-Process -Id $daemonPid -ErrorAction SilentlyContinue
if (-not $process) {
    Remove-Item -LiteralPath $lockPath -Force
    Write-Host "No process with pid $daemonPid. Removed the stale lock file."
    exit 0
}

# Guard against a reused pid. A process whose start time cannot be read
# (another user's, or a protected one) is not ours.
$isPython = $process.ProcessName -like 'python*'
$sameStart = $false
try {
    if ($info.started) {
        $epoch = New-Object DateTime 1970, 1, 1, 0, 0, 0, ([DateTimeKind]::Utc)
        $startedAt = ($process.StartTime.ToUniversalTime() - $epoch).TotalSeconds
        if ([Math]::Abs($startedAt - [double]$info.started) -le 5) {
            $sameStart = $true
        }
    } else {
        $sameStart = $true
    }
} catch {
    $sameStart = $false
}

if ($isPython -and $sameStart) {
    Stop-Process -Id $daemonPid -Force
    try {
        Wait-Process -Id $daemonPid -Timeout 10 -ErrorAction SilentlyContinue
    } catch {
    }
    if (Test-Path -LiteralPath $lockPath) {
        Remove-Item -LiteralPath $lockPath -Force
    }
    Write-Host "Stopped the running copy (pid $daemonPid). Discord clears the card when the connection closes."
} else {
    Remove-Item -LiteralPath $lockPath -Force
    Write-Host "pid $daemonPid now belongs to another program, so nothing was stopped. Removed the stale lock file."
}
