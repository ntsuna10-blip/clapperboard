[CmdletBinding()]
param(
    [switch]$KeepData,
    [switch]$Purge,
    [switch]$Yes
)

# Clapperboard uninstaller (no administrator rights).
# Default: remove every program file under the install root and keep <root>\data.
# -Purge also removes the data directory and needs -Yes.
# Ordering is deliberate. install.json is removed last, after every other program
# file, so a partially failed uninstall keeps its state and can be retried. The
# launcher is removed by Uninstall.cmd itself right after this script returns:
# cmd.exe keeps the running batch file open, so a detached timed delete of that
# path is both unnecessary and harmful (it also deletes the Uninstall.cmd of an
# install started against the same root immediately afterwards).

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

function Test-InData([string]$Target) {
    $resolved = [IO.Path]::GetFullPath($Target)
    return ($resolved -eq $dataDir) -or
        $resolved.StartsWith($dataDir + $separator, [StringComparison]::OrdinalIgnoreCase)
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
        $script:problems += ($Target + ": " + $_.Exception.Message)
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

# 1) program trees and state directories
foreach ($name in @("versions", "runtime", "bin", "install", "docs", "LICENSES")) {
    Remove-Target (Join-Path $root $name)
}
foreach ($name in @("MANIFEST.sha256", "logs", "receipts", "staging")) {
    Remove-Target (Join-Path $root $name)
}
# 2) anything left at the root except the data directory, the launcher and install.json
foreach ($item in @(Get-ChildItem -LiteralPath $root -Force)) {
    if (Test-InData $item.FullName) { continue }
    if ($item.Name -eq "Uninstall.cmd" -or $item.Name -eq "install.json") { continue }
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
# 4) the launcher: Uninstall.cmd deletes itself after this script returns (it sets
#    CLAPPERBOARD_UNINSTALL_LAUNCHER so we leave the file alone: cmd.exe keeps the
#    running batch readable even when the file is deleted, and deleting it here
#    would make the batch fail on its next line). A directly invoked uninstaller
#    has no such owner and removes the launcher here.
$launcherRemoval = "absent"
$launcherOwned = $false
if ($env:CLAPPERBOARD_UNINSTALL_LAUNCHER) {
    $launcherOwned = ([IO.Path]::GetFullPath($env:CLAPPERBOARD_UNINSTALL_LAUNCHER) -ieq
        [IO.Path]::GetFullPath($launcher))
}
if ($launcherOwned) {
    if (Test-Path -LiteralPath $launcher) { $launcherRemoval = "self-delete-on-launcher-exit" }
} elseif (Test-Path -LiteralPath $launcher) {
    try {
        Remove-Item -LiteralPath $launcher -Force -ErrorAction Stop
        $launcherRemoval = "removed"
    } catch {
        $launcherRemoval = "self-delete-on-launcher-exit"
    }
}
# 5) install.json last: when anything above failed, keep the install state so the
#    uninstall can be retried instead of failing later as "not installed".
if ($problems.Count) {
    $warnings += ("install.json kept so Uninstall.cmd can be retried after " +
        $problems.Count + " removal problem(s)")
} else {
    Remove-Target $installPath
}
$remain = @()
if (Test-Path -LiteralPath $root) {
    $remain = @(Get-ChildItem -LiteralPath $root -Force | Select-Object -ExpandProperty Name)
    if (-not $remain.Count) {
        try { Remove-Item -LiteralPath $root -Force -ErrorAction Stop } catch { }
    }
}
$receipt = [ordered]@{
    schema = "clapperboard-uninstall/1"
    action = "uninstall"
    root = $root
    removed_files = $programFiles
    data_kept = (-not $Purge.Present)
    kept_entries = $remain
    launcher_removal = $launcherRemoval
    warnings = $warnings
    problems = $problems
    at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
}
Write-Output ($receipt | ConvertTo-Json -Depth 6)
if ($problems.Count) { exit 1 }
exit 0
