param([Parameter(Mandatory)][string]$Dest)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$bin = Join-Path $Dest 'bin'
if (Test-Path (Join-Path $bin 'ffmpeg.exe')) { exit 0 }
$url = 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-win64-gpl-8.1.zip'
$tmp = Join-Path $env:TEMP ("clapperboard-ffmpeg-" + [guid]::NewGuid())
New-Item -ItemType Directory -Force $tmp, $bin | Out-Null
try {
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  Invoke-WebRequest -UseBasicParsing $url -OutFile (Join-Path $tmp 'ffmpeg.zip')
  Expand-Archive (Join-Path $tmp 'ffmpeg.zip') $tmp -Force
  $root = Get-ChildItem $tmp -Directory | Select-Object -First 1
  Copy-Item (Join-Path $root.FullName 'bin\*.exe') $bin -Force
  Copy-Item (Join-Path $root.FullName 'LICENSE.txt') (Join-Path $Dest 'LICENSE.txt') -Force -ErrorAction SilentlyContinue
  Set-Content (Join-Path $Dest 'SOURCE.txt') "Downloaded by the user at install time from $url (FFmpeg, GPL). Not redistributed by Clapperboard."
} finally { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }
