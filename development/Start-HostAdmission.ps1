$ErrorActionPreference = 'Stop'

# Operator evidence: the task result is the server's lifetime exit code, so a later
# termination of Studio also lands as LastResult != 0. These lines let an operator
# distinguish a real start failure from a server that started and was stopped later.
function Write-HostAdmissionLog([string]$Message) {
    try {
        $directory = Join-Path $env:LOCALAPPDATA 'LS5/logs'
        [IO.Directory]::CreateDirectory($directory) | Out-Null
        $line = '{0} {1}{2}' -f (Get-Date).ToString('o'), $Message, [Environment]::NewLine
        [IO.File]::AppendAllText((Join-Path $directory 'managed-production.log'), $line,
                                 [Text.UTF8Encoding]::new($false))
    } catch {
    }
}

$startedAt = Get-Date
Write-HostAdmissionLog ('start wrapper_pid=' + $PID + ' script=' + $PSScriptRoot)
$config = Join-Path $env:LOCALAPPDATA 'LS5/host-startup.json'
$info = [IO.File]::ReadAllText($config, [Text.UTF8Encoding]::new($false, $true)) | ConvertFrom-Json
$expected = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).ProviderPath
if ($info.checkout -ne $expected) { throw 'LS5 startup checkout mismatch.' }
Set-Location -LiteralPath $expected
$env:LS5_HOST_ADMISSION = '1'
$env:LS5_DATA_DIR = $info.data_dir
$env:LS5_COMFY_SESSION_ROOT = $info.comfy_session_root
if ($info.runtime_root) { $env:LS5_RUNTIME_ROOT = $info.runtime_root }
if ($info.vision_root) { $env:LS5_VISION_DIR = $info.vision_root }
$ls5Args = @('-X', 'utf8', '-B', '-m', 'studio', '--data-dir', $info.data_dir)
if ($info.studio_port) { $ls5Args += @('--port', [string]$info.studio_port) }
foreach ($workspace in $info.yoko_workspace) {
    $ls5Args += @('--yoko-workspace', $workspace)
}
foreach ($entry in $info.yoko_production_workspace) {
    $ls5Args += @('--yoko-production-workspace', $entry.workspace, $entry.profile)
}
if ($info.voice_python) { $env:LS5_QUEUE_VOICE_PYTHON = $info.voice_python }
if ($info.asr_model) { $env:LS5_QUEUE_ASR_MODEL = $info.asr_model }
Write-HostAdmissionLog ('launch checkout=' + $expected + ' data_dir=' + $info.data_dir + ' port=' + $info.studio_port)
& $info.python @ls5Args
$exitCode = $LASTEXITCODE
Write-HostAdmissionLog ('exit code=' + $exitCode + ' elapsed_s=' + [math]::Round(((Get-Date) - $startedAt).TotalSeconds, 3))
exit $exitCode

