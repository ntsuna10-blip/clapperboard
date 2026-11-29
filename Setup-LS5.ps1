[CmdletBinding()]
param([string]$Root)

# The portable package ships its own bundled runtime (CPython plus the pinned
# wheels and the FFmpeg subset under <package>\runtime), so there is no Python
# environment to create and nothing to download.  This script is kept for
# compatibility and points at the per-user installer instead.

$ErrorActionPreference = 'Stop'
$package = Split-Path -Parent $PSCommandPath
Write-Host 'Clapperboard ships a bundled runtime; no Python environment needs to be created.'
Write-Host ("next step: run " + (Join-Path $package 'Install.cmd') + " (per-user install, no admin rights)")
if ($Root) { Write-Host ("requested install root: " + $Root + " (pass -Root to Install.cmd)") }
