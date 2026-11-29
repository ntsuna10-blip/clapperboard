[CmdletBinding()]
param(
    [switch]$KeepData,
    [switch]$Purge,
    [switch]$Yes
)

# Clapperboard uninstaller (no administrator rights).
# Default: remove every program file under the install root and keep <root>\data.
# -Purge also removes the data directory and needs -Yes.
#
# Retry contract: install\, install\Uninstall.ps1 and install.json are the last
# things this script removes. If any file cannot be removed (for example the Studio
# backend is still running from this root), the script exits 1 and keeps
# install\Uninstall.ps1 plus install.json, so Uninstall.cmd can simply be run again
# after the lock is released. The launcher is removed by Uninstall.cmd only when
# this script returns 0.
#
# A Studio backend recorded by bin\clapperboard.py in logs\studio.json is stopped
# before the runtime is touched: best effort, bounded, and only when the process
# really belongs to this install root. If it cannot be stopped, or any other
# process from this install root is still running, nothing is removed and a clear
# retry instruction is reported.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$installPath = Join-Path $root "install.json"
if (-not (Test-Path -LiteralPath $installPath)) {
    Write-Error ("not installed: install.json is missing in " + $root)
    exit 1
}
if ($Purge -and -not $Yes) {
    Write-Error "-Purge also deletes <root>\data; re-run Uninstall.cmd --purge --yes to confirm."
    exit 1
}
$dataDir = [IO.Path]::GetFullPath((Join-Path $root "data"))
$separator = [IO.Path]::DirectorySeparatorChar
$problems = @()
$warnings = @()
$launcher = Join-Path $root "Uninstall.cmd"
$installDir = Join-Path $root "install"
$uninstallScript = Join-Path $installDir "Uninstall.ps1"
$rootPrefix = ([IO.Path]::GetFullPath($root).TrimEnd("\")) + "\"
$backend = $null
$retryHint = ("close the program using files under " + $root +
    " (usually the Studio backend opened by Start.cmd), then run Uninstall.cmd again")

# Keep the uninstaller script in memory before deleting anything: if a removal runs
# all the way down to the last file but the final directory/state delete fails, the
# script is written back instead of leaving a tree that cannot be uninstalled again.
$uninstallScriptBytes = $null
$scriptPath = $PSCommandPath
if (-not $scriptPath) { $scriptPath = $MyInvocation.MyCommand.Path }
if ($scriptPath) {
    try { $uninstallScriptBytes = [IO.File]::ReadAllBytes($scriptPath) } catch { $uninstallScriptBytes = $null }
}

function Test-InData([string]$Target) {
    $resolved = [IO.Path]::GetFullPath($Target)
    return ($resolved -eq $script:dataDir) -or
        $resolved.StartsWith($script:dataDir + $script:separator, [StringComparison]::OrdinalIgnoreCase)
}

function Remove-Target([string]$Target) {
    if (Test-InData $Target) { return }
    if (-not (Test-Path -LiteralPath $Target)) { return }
    if ((Split-Path -Leaf $Target) -eq "Uninstall.cmd") { return }
    try {
        if (Test-Path -LiteralPath $Target -PathType Leaf) {
            Remove-Item -LiteralPath $Target -Force -ErrorAction Stop
        } else {
            Remove-Item -LiteralPath $Target -Recurse -Force -ErrorAction Stop
        }
    } catch {
        $message = ($Target + ": " + $_.Exception.Message)
        if ($script:problems -notcontains $message) { $script:problems += $message }
    }
}

function Restore-RetryFile([string]$Path, $Bytes) {
    if ($null -eq $Bytes) { return $false }
    try {
        $parent = Split-Path -Parent $Path
        if ($parent -and -not (Test-Path -LiteralPath $parent)) {
            New-Item -ItemType Directory -Force -Path $parent | Out-Null
        }
        [IO.File]::WriteAllBytes($Path, $Bytes)
        return $true
    } catch {
        return $false
    }
}

function Get-OwnedProcessIds {
    $ids = @()
    foreach ($candidate in @(Get-Process -ErrorAction SilentlyContinue)) {
        $path = $null
        try { $path = $candidate.Path } catch { $path = $null }
        if (-not $path) { continue }
        try { $full = [IO.Path]::GetFullPath($path) } catch { continue }
        if ($full.StartsWith($script:rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
            $ids += [int]$candidate.Id
        }
    }
    return $ids
}

function Stop-RecordedBackend {
    $statePath = Join-Path $script:root "logs\studio.json"
    if (-not (Test-Path -LiteralPath $statePath -PathType Leaf)) { return }
    $backendPid = 0
    $origin = ""
    try {
        $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($null -ne $state.pid) { $backendPid = [int]$state.pid }
        if ($null -ne $state.origin) { $origin = "" + $state.origin }
    } catch {
        $script:warnings += ("logs\studio.json could not be read: " + $_.Exception.Message)
        return
    }
    if ($backendPid -le 0) { return }
    $process = Get-Process -Id $backendPid -ErrorAction SilentlyContinue
    if (-not $process) { return }
    $processPath = $null
    try { $processPath = [IO.Path]::GetFullPath($process.Path) } catch { $processPath = $null }
    if (-not $processPath) {
        $script:problems += ("the Studio backend recorded in logs\studio.json (pid " +
            $backendPid + ") is still running and its program path cannot be read; stop it and run Uninstall.cmd again")
        return
    }
    if (-not $processPath.StartsWith($script:rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        $script:warnings += ("logs\studio.json names pid " + $backendPid + " (" + $processPath +
            "), which is not part of " + $script:root + "; it was left untouched")
        return
    }
    $label = "the Studio backend (pid " + $backendPid
    if ($origin) { $label += ", " + $origin }
    $label += ")"
    try {
        Stop-Process -Id $backendPid -Force -ErrorAction Stop
    } catch {
        if (Get-Process -Id $backendPid -ErrorAction SilentlyContinue) {
            $script:problems += ($label + " could not be stopped: " + $_.Exception.Message +
                "; stop it manually and run Uninstall.cmd again")
            return
        }
    }
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Process -Id $backendPid -ErrorAction SilentlyContinue) -and ((Get-Date) -lt $deadline)) {
        Start-Sleep -Milliseconds 200
    }
    if (Get-Process -Id $backendPid -ErrorAction SilentlyContinue) {
        $script:problems += ($label + " did not exit within 20 seconds; stop it manually and run Uninstall.cmd again")
        return
    }
    $script:backend = [ordered]@{
        detected = $true
        pid = $backendPid
        origin = $origin
        stopped = $true
        action = "stopped before the bundled runtime was removed"
    }
    $script:warnings += ("stopped " + $label + " before the bundled runtime was removed")
}

# 0) A running backend locks runtime files and would leave a half-removed tree.
#    Stop the recorded backend; if anything from this install root is still running,
#    delete nothing and report how to retry.
Stop-RecordedBackend
if (-not $problems.Count) {
    $deadline = (Get-Date).AddSeconds(20)
    while (@(Get-OwnedProcessIds).Count -and ((Get-Date) -lt $deadline)) {
        Start-Sleep -Milliseconds 250
    }
    $remaining = @(Get-OwnedProcessIds)
    if ($remaining.Count) {
        $problems += ("programs from this install root are still running (pid " +
            ($remaining -join ", ") + "); stop them and run Uninstall.cmd again")
    }
}

# count the program files first (data directory excluded)
$programFiles = 0
foreach ($item in Get-ChildItem -LiteralPath $root -Force) {
    if (Test-InData $item.FullName) { continue }
    if ($item.PSIsContainer) {
        $programFiles += @(Get-ChildItem -LiteralPath $item.FullName -Recurse -File -Force).Count
    } else {
        $programFiles += 1
    }
}

# 1) program trees and state directories, except install\ (removed last)
foreach ($name in @("versions", "runtime", "bin", "docs", "LICENSES")) {
    Remove-Target (Join-Path $root $name)
}
foreach ($name in @("MANIFEST.sha256", "logs", "receipts", "staging")) {
    Remove-Target (Join-Path $root $name)
}
# 2) anything left at the root except the data directory, install\, the launcher and install.json
foreach ($item in @(Get-ChildItem -LiteralPath $root -Force)) {
    if (Test-InData $item.FullName) { continue }
    if ($item.Name -eq "Uninstall.cmd" -or $item.Name -eq "install.json" -or $item.Name -eq "install") { continue }
    Remove-Target $item.FullName
}
# 3) optional purge of the data directory
if ($Purge) {
    try {
        if (Test-Path -LiteralPath $dataDir) {
            Remove-Item -LiteralPath $dataDir -Recurse -Force -ErrorAction Stop
        }
    } catch {
        $problems += ("data: " + $_.Exception.Message)
    }
}
# 4) install\ and install.json last. install\ is removed only after every other
#    program file, and Uninstall.ps1 is the last file inside it: a locked sibling
#    keeps the retry script, and a failure here restores the retry script.
if (-not $problems.Count) {
    if (Test-Path -LiteralPath $installDir -PathType Leaf) {
        Remove-Target $installDir
    } elseif (Test-Path -LiteralPath $installDir -PathType Container) {
        foreach ($item in @(Get-ChildItem -LiteralPath $installDir -Force)) {
            if ((-not $item.PSIsContainer) -and ($item.Name -eq "Uninstall.ps1")) { continue }
            Remove-Target $item.FullName
        }
        if (-not $problems.Count) {
            Remove-Target $uninstallScript
        }
        if ((-not $problems.Count) -and (Test-Path -LiteralPath $installDir -PathType Container)) {
            try {
                if (-not @(Get-ChildItem -LiteralPath $installDir -Force).Count) {
                    Remove-Item -LiteralPath $installDir -Force -ErrorAction Stop
                }
            } catch {
                $problems += ($installDir + ": " + $_.Exception.Message)
            }
            if ($problems.Count) {
                if (Restore-RetryFile $uninstallScript $uninstallScriptBytes) {
                    $warnings += "restored install\Uninstall.ps1 so Uninstall.cmd can be retried"
                } else {
                    $warnings += ("install\Uninstall.ps1 could not be restored; run Install.cmd -Force or delete " +
                        $root + " manually")
                }
            }
        }
    }
    if (-not $problems.Count) {
        Remove-Target $installPath
        if ($problems.Count) {
            if (Restore-RetryFile $uninstallScript $uninstallScriptBytes) {
                $warnings += "restored install\Uninstall.ps1 because install.json could not be removed; Uninstall.cmd can be retried"
            } else {
                $warnings += ("install\Uninstall.ps1 could not be restored; run Install.cmd -Force or delete " +
                    $root + " manually")
            }
        }
    }
}
# 5) the launcher: Uninstall.cmd deletes itself after this script returns 0. A failed
#    uninstall keeps it, and a directly invoked uninstaller removes it only on success.
$launcherRemoval = "absent"
if (Test-Path -LiteralPath $launcher) {
    if ($problems.Count) {
        $launcherRemoval = "kept-for-retry"
    } else {
        $launcherOwned = $false
        if ($env:CLAPPERBOARD_UNINSTALL_LAUNCHER) {
            $launcherOwned = ([IO.Path]::GetFullPath($env:CLAPPERBOARD_UNINSTALL_LAUNCHER) -ieq
                [IO.Path]::GetFullPath($launcher))
        }
        if ($launcherOwned) {
            $launcherRemoval = "self-delete-on-launcher-exit"
        } else {
            try {
                Remove-Item -LiteralPath $launcher -Force -ErrorAction Stop
                $launcherRemoval = "removed"
            } catch {
                $launcherRemoval = "self-delete-on-launcher-exit"
            }
        }
    }
}
$remain = @()
if (Test-Path -LiteralPath $root) {
    $remain = @(Get-ChildItem -LiteralPath $root -Force | Select-Object -ExpandProperty Name)
    if (-not $remain.Count) {
        try { Remove-Item -LiteralPath $root -Force -ErrorAction Stop } catch { }
    }
}
if (($problems.Count -gt 0) -and
    (Test-Path -LiteralPath $uninstallScript -PathType Leaf) -and
    (Test-Path -LiteralPath $installPath -PathType Leaf)) {
    $warnings += "install\Uninstall.ps1 and install.json were kept so Uninstall.cmd can be retried"
}
$retryNeeded = ($problems.Count -gt 0)
$receipt = [ordered]@{
    schema = "clapperboard-uninstall/1"
    action = "uninstall"
    root = $root
    removed_files = $programFiles
    data_kept = (-not $Purge.IsPresent)
    kept_entries = $remain
    launcher_removal = $launcherRemoval
    warnings = $warnings
    problems = $problems
    retry_needed = $retryNeeded
    retry_hint = $(if ($retryNeeded) { $retryHint } else { $null })
    backend = $backend
    at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
}
Write-Output ($receipt | ConvertTo-Json -Depth 6)
if ($retryNeeded) {
    [Console]::Error.WriteLine("")
    [Console]::Error.WriteLine("Uninstall did not finish; install\Uninstall.ps1 and install.json were kept.")
    foreach ($problem in $problems) {
        [Console]::Error.WriteLine("  - " + $problem)
    }
    [Console]::Error.WriteLine("  " + $retryHint + ".")
    exit 1
}
exit 0
