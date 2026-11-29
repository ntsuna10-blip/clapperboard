[CmdletBinding()]
param(
    [string]$Root,
    [switch]$InPlace,
    [switch]$Force
)

# Clapperboard per-user installer (no administrator rights, no registry, no service).
# The package ships its own runtime; this script copies and verifies the program
# files, checks the bundled interpreter and FFmpeg, creates the data directory and
# writes install.json. Re-running it is refused unless -Force is given.

$ErrorActionPreference = "Stop"
$package = Split-Path -Parent $PSScriptRoot

function Write-Utf8Json([string]$Path, $Payload) {
    $text = $Payload | ConvertTo-Json -Depth 8
    [IO.File]::WriteAllText($Path, $text + "`n", (New-Object Text.UTF8Encoding($false)))
}

function Get-FileDigest([string]$Path) {
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-Manifest([string]$Path) {
    $entries = [ordered]@{}
    foreach ($line in Get-Content -LiteralPath $Path) {
        if (-not $line.Trim()) { continue }
        $digest = $line.Substring(0, 64)
        $relative = $line.Substring(66)
        $entries[$relative] = $digest
    }
    return $entries
}

$manifestPath = Join-Path $package "MANIFEST.sha256"
if (-not (Test-Path -LiteralPath $manifestPath)) {
    Write-Error "MANIFEST.sha256 is missing next to Install.cmd; the package is incomplete."
    exit 1
}
$manifest = Get-Manifest $manifestPath
if (-not $Root) { $Root = $env:LS5_INSTALL_ROOT }
if (-not $Root) { $Root = Join-Path $env:LOCALAPPDATA "Clapperboard" }
$root = [IO.Path]::GetFullPath($Root)
$packageFull = [IO.Path]::GetFullPath($package).TrimEnd("\")
$rootFull = $root.TrimEnd("\")
$inPlaceMode = $InPlace.IsPresent -or ($rootFull -ieq $packageFull)

if (-not $inPlaceMode) {
    if (Test-Path -LiteralPath (Join-Path $rootFull "install.json")) {
        if (-not $Force) {
            Write-Error ("Clapperboard is already installed at " + $rootFull +
                ". Use update.cmd there, Uninstall.cmd first, or pass -Force to replace it.")
            exit 1
        }
    }
    New-Item -ItemType Directory -Force -Path $rootFull | Out-Null
    $programDirs = @("runtime", "versions", "bin", "install", "docs", "LICENSES")
    foreach ($name in $programDirs) {
        $source = Join-Path $packageFull $name
        if (-not (Test-Path -LiteralPath $source -PathType Container)) {
            Write-Error ("package directory missing: " + $name)
            exit 1
        }
        Copy-Item -LiteralPath $source -Destination $rootFull -Recurse -Force
    }
    foreach ($file in Get-ChildItem -LiteralPath $packageFull -File) {
        Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $rootFull $file.Name) -Force
    }
}

$missing = @()
$changed = @()
foreach ($relative in $manifest.Keys) {
    $target = Join-Path $rootFull $relative
    if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { $missing += $relative; continue }
    if ((Get-FileDigest $target) -ne $manifest[$relative]) { $changed += $relative }
}
if ($missing.Count -or $changed.Count) {
    Write-Error ("installed tree does not match MANIFEST.sha256: " + $missing.Count +
        " missing, " + $changed.Count + " changed; first: " +
        (($missing + $changed) | Select-Object -First 5) -join ", ")
    exit 1
}

$python = Join-Path $rootFull "runtime\python\python.exe"
$ffprobe = Join-Path $rootFull "runtime\ffmpeg\bin\ffprobe.exe"
if (-not (Test-Path -LiteralPath $python)) { Write-Error "bundled interpreter missing"; exit 1 }
# No double quotes in the probe: Windows PowerShell 5.1 strips them when it
# rebuilds a native command line (the original rc.5 setup-script defect).
$importCheck = 'import mcp, pydantic, PIL, win32api, pywintypes, pythoncom, cryptography, uvicorn, jsonschema, jwt, truststore, starlette, anyio, httpx2, packaging; import sys; sys.exit(0)'
$importOutput = & $python -Es -X utf8 -B -c $importCheck 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Error ("bundled runtime import check failed: " + ($importOutput -join " "))
    exit 1
}
# Read the whole process output before selecting the first line: piping a native
# command into Select-Object -First 1 closes the pipeline early, so PowerShell can
# stop ffprobe and report a non-zero exit code for a healthy runtime.
$ffprobeLines = @(& $ffprobe -version 2>&1)
if ($LASTEXITCODE -ne 0) { Write-Error "bundled ffprobe failed to start"; exit 1 }
$ffprobeOutput = $ffprobeLines | Select-Object -First 1

$dataDir = Join-Path $rootFull "data"
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
foreach ($name in @("logs", "receipts")) { New-Item -ItemType Directory -Force -Path (Join-Path $rootFull $name) | Out-Null }

$version = Get-Content -LiteralPath (Join-Path $rootFull "version.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$runtimeManifest = Join-Path $rootFull "runtime\manifest.json"
$runtimeDigest = Get-FileDigest $runtimeManifest
$manifestDigest = Get-FileDigest (Join-Path $rootFull "MANIFEST.sha256")
$productVersion = "" + $version.product_version
$buildId = "" + $version.build_id
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
$elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$now = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
$install = [ordered]@{
    schema = "clapperboard-install/1"
    product = "Clapperboard"
    display_name = "拍板 Clapperboard"
    product_version = $productVersion
    build_id = $buildId
    current = $buildId
    previous = $null
    versions = @($buildId)
    root = $rootFull
    data_dir = $dataDir
    layout = "per-user"
    install_method = $(if ($inPlaceMode) { "in-place" } else { "copy" })
    requires_admin = $false
    elevated = $elevated
    registry_writes = 0
    installed_at = $now
    files_verified = $manifest.Count
    manifest = [ordered]@{
        path = "MANIFEST.sha256"
        sha256 = $manifestDigest
        entries = $manifest.Count
    }
    runtime = [ordered]@{
        manifest_sha256 = $runtimeDigest
        python = "3.14.10"
        ffmpeg = $ffprobeOutput
    }
}
Write-Utf8Json (Join-Path $rootFull "install.json") $install
# Bundled optional plugins: install the payload copies into <root>/data/plugins so a
# fresh user can use creative cards without a separate plugin install.
$ctl = Join-Path $rootFull "bin\clapperboard.py"
$bootstrapOutput = & $python -Es -X utf8 -B $ctl bootstrap-plugins 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Error ("bundled plugin bootstrap failed: " + (($bootstrapOutput | Select-Object -Last 6) -join " "))
    exit 1
}
$bootstrap = $null
try { $bootstrap = ((($bootstrapOutput | ForEach-Object { [string]$_ }) -join "`n") | ConvertFrom-Json) } catch { $bootstrap = $null }
if ($bootstrap -and $bootstrap.plugins) {
    $install.bundled_plugins = @($bootstrap.plugins | ForEach-Object { ([string]$_.id + "@" + [string]$_.version) })
} else {
    $install.bundled_plugins = @()
}
Write-Utf8Json (Join-Path $rootFull "install.json") $install
$receipt = [ordered]@{
    schema = "clapperboard-install-receipt/1"
    action = "install"
    build_id = $buildId
    product_version = $productVersion
    root = $rootFull
    data_dir = $dataDir
    files_verified = $manifest.Count
    runtime_manifest_sha256 = $runtimeDigest
    manifest = [ordered]@{
        path = "MANIFEST.sha256"
        sha256 = $manifestDigest
        entries = $manifest.Count
    }
    bundled_plugins = @($install.bundled_plugins)
    elevated = $elevated
    at = $now
}
Write-Utf8Json (Join-Path (Join-Path $rootFull "receipts") ("install-" + $buildId + ".json")) $receipt

Write-Output ("Clapperboard " + $productVersion + " installed to " + $rootFull)
Write-Output ("verified " + $manifest.Count + " files; data directory: " + $dataDir)
Write-Output "start the Studio backend with Start.cmd in the install root"
exit 0
