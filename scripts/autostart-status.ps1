$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskName 'Pixiv AutoTranslate Backend' -ErrorAction SilentlyContinue
if ($task) {
    $info = Get-ScheduledTaskInfo -TaskName $task.TaskName
    [pscustomobject]@{ TaskName=$task.TaskName; State=[string]$task.State;
        LastRunTime=$info.LastRunTime; LastTaskResult=$info.LastTaskResult } | Format-List
} else { Write-Output 'Automatic startup is not installed.' }
try {
    Invoke-RestMethod -Uri 'http://127.0.0.1:8000/health' -TimeoutSec 3 | ConvertTo-Json -Depth 4
} catch {
    Write-Output 'Backend is not ready yet. It may still be loading models.'
    $log = Join-Path (Split-Path -Parent $PSScriptRoot) 'backend\.cache\logs\startup.log'
    if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log -Tail 12 }
}
