<#
.SYNOPSIS
Run the 5 priority scenarios through the independent Rust harness against the mock.

.EXAMPLE
.\scripts\run_rust.ps1
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8765",
    [string]$Bin = "",
    [string]$Root = "",
    [string[]]$Scenarios = @(
        "happy_tool_call", "malformed_tool_json", "http_429",
        "truncated_sse", "cut_after_full_args"
    )
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
if (-not $Bin) { $Bin = Join-Path $repoRoot 'mini-harness\target\release\oppa-mini-harness.exe' }
if (-not (Test-Path $Bin)) { throw "Rust harness binary not found at $Bin (run 'cargo build --release' in mini-harness/)" }
if (-not $Root) { $Root = Join-Path $env:TEMP 'oppa-rust-ws' }
New-Item -ItemType Directory -Force -Path $Root | Out-Null
@'
# OPPA Rust Harness Workspace
OPPA_MILESTONE_SENTINEL
'@ | Set-Content -Encoding utf8 (Join-Path $Root 'README.md')

foreach ($s in $Scenarios) {
    $runId = "rs_$s"
    Remove-Item (Join-Path $repoRoot "traces\$runId.jsonl") -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $Root 'marker.txt') -ErrorAction SilentlyContinue
    & $Bin --base-url $BaseUrl --scenario $s --run-id $runId --root $Root
    $lines = if (Test-Path (Join-Path $Root 'marker.txt')) { (Get-Content (Join-Path $Root 'marker.txt')).Count } else { 0 }
    Write-Output "$s marker_lines=$lines"
}
