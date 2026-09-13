[CmdletBinding()]
param([switch]$NoStart)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$pythonw = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
$launcher = Join-Path $PSScriptRoot 'background_backend.py'
$taskName = 'Pixiv AutoTranslate Backend'
$arguments = '"' + $launcher + '"'
if (!(Test-Path -LiteralPath $pythonw)) { throw "Missing $pythonw. Set up the root .venv first." }
& $python $launcher --check
if ($LASTEXITCODE -ne 0) { throw 'Backend installation check failed.' }

$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing -and ($existing.Actions.Execute -ne $pythonw -or $existing.Actions.Arguments -ne $arguments)) {
    throw "A different task named '$taskName' already exists. Inspect it before replacing it."
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory (Join-Path $projectRoot 'backend')
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
$trigger.Delay = 'PT15S'
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "Start Pixiv AutoTranslate from $projectRoot at sign-in. Logs: backend\.cache\logs\startup.log" -Force | Out-Null
if (!$NoStart) { Start-ScheduledTask -TaskName $taskName }
Write-Output "Installed '$taskName' for $identity. Automatic startup begins 15 seconds after sign-in."
Write-Output 'Use scripts\autostart-status.ps1 to check readiness. Initial model warmup may take several minutes.'
