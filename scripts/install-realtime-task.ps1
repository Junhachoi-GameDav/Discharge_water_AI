[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$PythonPath,
    [int]$IntervalMinutes = -1,
    [string]$TaskName = 'Reservoir-Realtime-10min',
    [switch]$Uninstall
)
$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

if ($Uninstall) {
    if ($PSCmdlet.ShouldProcess($TaskName, 'Remove reservoir collection task')) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    }
    return
}

. (Join-Path $PSScriptRoot 'read-config.ps1')
$hydroConfig = Read-HydroConfig -RepositoryRoot $repoRoot
if ([string]::IsNullOrWhiteSpace($PythonPath)) {
    $PythonPath = [string]$hydroConfig.paths.python
}
if ($IntervalMinutes -eq -1) {
    $IntervalMinutes = [int]$hydroConfig.collection.intervalMinutes
}
if ($IntervalMinutes -lt 1 -or $IntervalMinutes -gt 1440) {
    throw 'IntervalMinutes must be an integer from 1 through 1440.'
}
if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw 'Configured model Python executable does not exist.'
}

$now = Get-Date
$next = $now.Date.AddMinutes(([math]::Floor($now.TimeOfDay.TotalMinutes / $IntervalMinutes) + 1) * $IntervalMinutes)
$wrapper = Join-Path $PSScriptRoot 'run-realtime.ps1'
$wrapperArguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$wrapper`" -ConfigFile `"$($hydroConfig.ConfigPath)`" -PythonPath `"$PythonPath`""
$powerShell = (Get-Command powershell.exe -ErrorAction Stop).Source
$action = New-ScheduledTaskAction -Execute $powerShell -Argument $wrapperArguments -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -Once -At $next -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
$executionMinutes = [math]::Max(1, $IntervalMinutes - 1)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes $executionMinutes) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$task = New-ScheduledTask -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description "Collect actual reservoir observations every $IntervalMinutes minutes; process changed months; infer and atomically publish validated snapshot. Never trains models."

if ($PSCmdlet.ShouldProcess($TaskName, "Register background reservoir refresh every $IntervalMinutes minutes")) {
    Register-ScheduledTask -TaskName $TaskName -InputObject $task -Force | Select-Object TaskName, State
    Get-ScheduledTaskInfo -TaskName $TaskName | Select-Object NextRunTime, LastTaskResult
}