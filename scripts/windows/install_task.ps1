# Run once from a trusted checkout. Re-running replaces the old twice-weekly task.
[CmdletBinding()]
param([switch]$Publish, [switch]$Claude)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $root
$taskName = "Auction Agent weekly crawl"
$runner = Join-Path $PSScriptRoot "run_publish.ps1"
$python = Join-Path $root "venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { $python = Join-Path $root ".venv\Scripts\python.exe" }
if (-not (Test-Path -LiteralPath $python)) {
    & py -3 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.11 or later with the Windows Python launcher.' }
}
& $python -m pip install -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. The task has not been changed.' }

$options = @('--check-config')
$flags = ''
if ($Publish) { $options += '--publish'; $flags += ' -Publish' }
if ($Claude) { $options += '--claude'; $flags += ' -Claude' }
& $python -m auction_agent.scheduler @options
if ($LASTEXITCODE -ne 0) { throw 'Check the local .env and auction schedule. The task has not been changed.' }

$account = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory $root `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`"$flags"
# Omitting RepetitionDuration makes this a repeating trigger with no end date.
$triggers = @(
    New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
    New-ScheduledTaskTrigger -AtLogOn -User $account
)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Settings $settings `
    -User $account -Description 'Check the Paris sale schedule and finish any due catalogue.' -Force | Out-Null
Write-Host "Registered '$taskName' for $account. First check in one minute, then every 15 minutes and at login."
Write-Host "Publish to private Blob = $Publish. Claude reviews = $Claude."
Write-Host 'For signed-out operation, set Run whether user is logged on or not in Task Scheduler after installation.'
