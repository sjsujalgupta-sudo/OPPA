<#
.SYNOPSIS
Run one scripted OPPA scenario through pinned OpenCode V2 against the local mock.

.EXAMPLE
.\scripts\run_opencode.ps1 -Scenario happy_tool_call -RunId oc_happy_1
#>
param(
    [Parameter(Mandatory = $true)][string]$Scenario,
    [string]$RunId = "",
    [string]$Prompt = "Read README.md and summarize it.",
    [ValidateSet("opencode", "oppa")][string]$Profile = "opencode",
    [string]$BaseUrl = "http://127.0.0.1:8765",
    [string]$OpenCodeExe = "",
    [string]$HomeDir = "",
    [string]$Workspace = ""
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
if (-not $RunId) { $RunId = "oc_$Scenario" }
if (-not $HomeDir) { $HomeDir = Join-Path $env:TEMP 'oppa-v2-home' }
if (-not $Workspace) { $Workspace = Join-Path $env:TEMP 'oppa-v2-ws' }
if (-not $OpenCodeExe) {
    $OpenCodeExe = Join-Path $env:TEMP 'oppa-v2-cli\node_modules\@opencode\cli-windows-x64\bin\opencode.exe'
}
if (-not (Test-Path $OpenCodeExe)) {
    throw "OpenCode V2 executable not found at $OpenCodeExe (see README Phase 0 for pinning @opencode/cli@2.7.0)"
}

New-Item -ItemType Directory -Force -Path $HomeDir, $Workspace, (Join-Path $HomeDir '.config\opencode') | Out-Null
$readme = Join-Path $Workspace 'README.md'
if (-not (Test-Path $readme)) {
    @'
# OPPA First Milestone
This README file contains the sentinel OPPA_MILESTONE_SENTINEL for the wiring check.
'@ | Set-Content -Encoding utf8 $readme
}
$cfg = @'
{
  "$schema": "https://opencode.ai/config.json",
  "model": "oppa/mock",
  "providers": {
    "oppa": {
      "name": "OPPA Mock",
      "env": ["OPPA_API_KEY"],
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": { "baseURL": "http://127.0.0.1:8765/v1" },
      "models": { "mock": { "name": "OPPA Mock", "capabilities": { "tools": true } } }
    }
  }
}
'@
$cfg | Set-Content -Encoding utf8 (Join-Path $Workspace 'opencode.jsonc')
$cfg | Set-Content -Encoding utf8 (Join-Path $HomeDir '.config\opencode\opencode.jsonc')

Remove-Item (Join-Path $repoRoot "traces\$RunId.jsonl") -ErrorAction SilentlyContinue
$body = @{ scenario = $Scenario; run_id = $RunId; profile = $Profile } | ConvertTo-Json -Compress
$reset = Invoke-RestMethod -Method Post -Uri "$BaseUrl/control/reset" -Body $body -ContentType 'application/json'
Write-Output "reset: scenario=$($reset.active_scenario) profile=$($reset.active_profile) run_id=$($reset.run_id)"

$env:HOME = $HomeDir
$env:USERPROFILE = $HomeDir
$env:XDG_CONFIG_HOME = Join-Path $HomeDir '.config'
$env:XDG_DATA_HOME = Join-Path $HomeDir '.local\share'
$env:OPPA_API_KEY = 'dummy'
$env:OPENCODE_LOG_LEVEL = 'DEBUG'

Push-Location $Workspace
try {
    $out = & $OpenCodeExe run --standalone --format json $Prompt
} finally {
    Pop-Location
}
$stdoutPath = Join-Path $repoRoot "traces\$RunId.stdout.jsonl"
$out | Set-Content -Encoding utf8 $stdoutPath
Write-Output "stdout: $stdoutPath ($($out.Count) lines)"
Write-Output "trace:  $(Join-Path $repoRoot "traces\$RunId.jsonl")"
