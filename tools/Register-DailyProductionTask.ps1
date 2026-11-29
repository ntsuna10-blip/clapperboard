[CmdletBinding(SupportsShouldProcess)]
param(
    [switch]$Enable
)

$ErrorActionPreference = 'Stop'

# Exactly one fixed task name. This script never manages any other scheduled task, so it
# can never create a second daily-production task under a different name.
$taskName = 'LS5 Daily Production'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).ProviderPath
$wrapper = Join-Path $root 'tools\Daily-Production.cmd'
if (-not (Test-Path -LiteralPath $wrapper -PathType Leaf)) {
    throw "Daily production wrapper not found: $wrapper"
}

$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$trigger = New-ScheduledTaskTrigger -Daily -At ([datetime]::Today.Add([TimeSpan]::Parse('09:30')))
$action = New-ScheduledTaskAction -Execute $wrapper -WorkingDirectory $root
$principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue

$plan = [PSCustomObject]@{
    TaskName = $taskName
    Mode = $(if ($Enable) { 'enable' } else { 'dry-run' })
    Execute = $action.Execute
    WorkingDirectory = $action.WorkingDirectory
    Trigger = 'Daily at 09:30 local time'
    User = $owner
    LogonType = 'Interactive'
    RunLevel = 'Limited'
    MultipleInstances = 'IgnoreNew'
    ExistingTask = [bool]$existing
    EnableCommand = 'powershell -NoProfile -ExecutionPolicy Bypass -File "' + $PSCommandPath + '" -Enable'
}
$plan | ConvertTo-Json -Depth 3

if (-not $Enable) {
    Write-Output 'Dry run only: no scheduled task was created, changed, enabled or started.'
    exit 0
}

$verb = if ($existing) { 'Update' } else { 'Create' }
if (-not $PSCmdlet.ShouldProcess($taskName, "$verb the LS5 daily production scheduled task")) {
    Write-Output 'WhatIf: no scheduled task was created, changed, enabled or started.'
    exit 0
}

$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([System.Security.Principal.WindowsPrincipal]::new($identity)).IsInRole(
        [System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run Register-DailyProductionTask.ps1 -Enable from an Administrator PowerShell window (the dry run needs no elevation).'
}

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Prepared LS5 daily production: runs tools/Daily-Production.cmd at 09:30. When CREATIVE is blocked it exits 2 and produces no story or master.' -Force -Confirm:$false | Out-Null
Write-Output ("Registered scheduled task '" + $taskName + "' (replaced existing task: " + [bool]$existing + ").")
