# No git, package installation or credentials on the scheduled command line.
[CmdletBinding()]
param([switch]$Publish, [switch]$Claude)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $root
$python = Join-Path $root "venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { $python = Join-Path $root ".venv\Scripts\python.exe" }
$options = @()
if ($Publish) { $options += '--publish' }
if ($Claude) { $options += '--claude' }
$env:PYTHONIOENCODING = 'utf-8'
$code = 1
$lines = @('Python unavailable. Re-run install_task.ps1 with the intended options.')
if (Test-Path -LiteralPath $python) {
    $ErrorActionPreference = 'Continue'
    $lines = @(& $python -m auction_agent.scheduler @options 2>&1)
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
}
# Idle checks produce no output. Keep only a single short log per active month.
if ($lines.Count) {
    $logDir = Join-Path $root 'data\logs'
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $log = Join-Path $logDir ("scheduler-" + (Get-Date -Format 'yyyy-MM') + ".log")
    $lines | ForEach-Object { "$(Get-Date -Format o) $_" } | Out-File -LiteralPath $log -Encoding utf8 -Append
}
exit $code
