[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$taskName = 'Pixiv AutoTranslate Backend'
$expectedPython = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
$expectedArguments = '"' + (Join-Path $PSScriptRoot 'background_backend.py') + '"'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if (!$task) { Write-Output 'Automatic startup is already removed.'; return }
if ($task.Actions.Execute -ne $expectedPython -or $task.Actions.Arguments -ne $expectedArguments) {
    throw 'The task belongs to another installation. No changes were made.'
}
Stop-ScheduledTask -TaskName $taskName
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
Write-Output 'Automatic startup removed and its running task stopped. Project files, models, and caches are retained.'
