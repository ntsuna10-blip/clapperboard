[CmdletBinding()]
param(
    [switch]$KeepData,
    [switch]$Purge,
    [switch]$Yes
)

# Clapperboard uninstaller (no administrator rights).
# Default: remove every program file under the install root and keep <root>\data.
# -Purge also removes the data directory and needs -Yes.
# The running Uninstall.cmd cannot delete itself while cmd.exe still holds it, so
# its removal is scheduled in a detached process after this one exits.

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
$removed = 0
$problems = @()
$warnings = @()
$pendingCleanup = @()

function Test-InData([string]$Target) {
    $resolved = [IO.Path]::GetFullPath($Target)
    return ($resolved -eq $dataDir) -or
        $resolved.StartsWith($dataDir + $separator, [StringComparison]::OrdinalIgnoreCase)
}

function Remove-Target([string]$Target) {
    if (Test-InData $Target) { return }
    if (-not (Test-Path -LiteralPath $Target)) { return }
    $name = Split-Path -Leaf $Target
    if ($name -eq "Uninstall.cmd") {
        $script:pendingCleanup += $Target
        return
    }
    try {
        if (Test-Path -LiteralPath $Target -PathType Leaf) {
            Remove-Item -LiteralPath $Target -Force -ErrorAction Stop
            $script:removed += 1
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

# 1) program trees and install state
foreach ($name in @("versions", "runtime", "bin", "install", "docs", "LICENSES")) {
    Remove-Target (Join-Path $root $name)
}
foreach ($name in @("install.json", "MANIFEST.sha256", "logs", "receipts", "staging")) {
    Remove-Target (Join-Path $root $name)
}
# 2) anything left at the root except the data directory
foreach ($item in @(Get-ChildItem -LiteralPath $root -Force)) {
    if (Test-InData $item.FullName) { continue }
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
# 4) deferred removal of the running launcher
foreach ($target in $pendingCleanup) {
    $command = 'ping -n 3 127.0.0.1 >nul & del /f /q "' + $target + '"'
    try {
        Start-Process -FilePath $env:ComSpec -ArgumentList '/c', $command -WindowStyle Hidden | Out-Null
    } catch {
        $warnings += ("deferred removal failed for " + $target + ": " + $_.Exception.Message)
    }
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
    deferred_cleanup = $pendingCleanup
    warnings = $warnings
    problems = $problems
    at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
}
Write-Output ($receipt | ConvertTo-Json -Depth 6)
if ($problems.Count) { exit 1 }
exit 0
