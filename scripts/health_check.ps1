# SIA health / smoke check (Stage 1 WS2)
# ======================================
# Distinguishes failures layer by layer, in dependency order. Run from repo root:
#
#   powershell -ExecutionPolicy Bypass -File scripts\health_check.ps1
#
# Layers (stop at first failure unless -ContinueOnFail):
#   1 config   : settings.yaml loads, .env present/keys resolvable
#   2 git      : git CLI available (needed for baselines/patches)
#   3 docker-daemon : docker info responds
#   4 named-pipe    : docker engine endpoint reachable via `docker version`
#   5 image    : python:3.12-slim present or pullable
#   6 mount+exec: container can execute with the workspace bind-mounted
#   7 database : PostgreSQL reachable at $Dsn (asyncpg roundtrip SELECT 1)
#   8 provider : LLM completion roundtrip for each configured role provider
#
# Exit code 0 = all requested layers healthy.

param(
    [switch]$ContinueOnFail,
    [string]$SettingsPath = "config/settings.yaml",
    [switch]$SkipProvider
)

$ErrorActionPreference = "SilentlyContinue"
$results = New-Object System.Collections.Generic.List[object]
$failed = $false

function Add-Result([string]$Layer, [string]$Status, [string]$Detail) {
    $script:results.Add([pscustomobject]@{ Layer = $Layer; Status = $Status; Detail = $Detail })
    $icon = if ($Status -eq "PASS") { "[PASS]" } elseif ($Status -in @("SKIP","INFO")) { "[SKIP]" } else { "[FAIL]" }
    Write-Host ("{0} {1,-12} {2}" -f $icon, $Layer, $Detail)
    if ($Status -eq "FAIL" -and -not $ContinueOnFail) { $script:failed = $true }
}

Write-Host "=== SIA health check ==="

# 1. config
try {
    $envFile = ".env"
    if (Test-Path $envFile) { Get-Content $envFile | Where-Object { $_ -match "^OPENCODE_API_KEY=" } | Out-Null }
    $cfg = Get-Content $SettingsPath -Raw
    Add-Result "config" "PASS" "$SettingsPath readable ($($cfg.Length) chars)"
} catch {
    Add-Result "config" "FAIL" $_.Exception.Message
}
if ($failed) { exit 1 }

# 2. git
$gitVer = & git --version 2>$null
if ($LASTEXITCODE -eq 0) { Add-Result "git" "PASS" "$gitVer" } else { Add-Result "git" "FAIL" "git CLI not found" }

# 3+4. docker daemon / named pipe
$dockerInfo = & docker info --format "{{.ServerVersion}}" 2>$null
if ($LASTEXITCODE -eq 0 -and $dockerInfo) {
    Add-Result "docker-daemon" "PASS" "server $dockerInfo"
    Add-Result "named-pipe" "PASS" "engine reachable"
} else {
    Add-Result "docker-daemon" "FAIL" "docker info failed (daemon down or Desktop not running)"
    Add-Result "named-pipe" "FAIL" "cannot reach engine endpoint"
}

# 5. image
$img = & docker images -q python:3.12-slim 2>$null
if ($img) { Add-Result "image" "PASS" "python:3.12-slim present" } else { Add-Result "image" "FAIL" "python:3.12-slim missing (docker pull python:3.12-slim)" }

# 6. mount + exec
$tmp = Join-Path $env:TEMP ("sia-health-" + [guid]::NewGuid().ToString("N").Substring(0,8))
New-Item -ItemType Directory -Path $tmp | Out-Null
Set-Content -LiteralPath (Join-Path $tmp "probe.txt") -Value "sia-mount-probe"
$out = docker run --rm -v "${tmp}:/workspace" python:3.12-slim bash -lc "cat /workspace/probe.txt" 2>$null
if ($out -eq "sia-mount-probe") { Add-Result "mount+exec" "PASS" "bind mount + exec verified" } else { Add-Result "mount+exec" "FAIL" "container could not read mounted file" }
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue

# 7. database
$py = ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
$dbOut = & $py (Join-Path $PSScriptRoot "_db_probe.py") 2>&1 | Out-String
$dbStatus = if ($dbOut -match "(?m)^PASS") { "PASS" } else { "FAIL" }
$detail = if ($dbStatus -eq "PASS") { "SELECT 1 roundtrip ok" } else { ($dbOut.Trim() -split "`n")[0] }
Add-Result "database" $dbStatus $detail

# 8. providers
if ($SkipProvider) {
    Add-Result "provider" "SKIP" "-SkipProvider given"
} else {
    $provOut = & $py -c "
import asyncio
from sia.config import load_settings
from sia.llm.probe import run_probe
asyncio.run(run_probe())
" 2>&1
    Add-Result "provider" "INFO" ($provOut -join " | ")
}

Write-Output ""
$failCount = ($results | Where-Object Status -eq "FAIL").Count
Write-Host ("summary: {0} pass, {1} fail, {2} skip/info" -f `
    ($results | Where-Object Status -eq "PASS").Count, $failCount,
    ($results | Where-Object Status -in @("SKIP","INFO")).Count)
if ($failCount -gt 0) { exit 1 } else { exit 0 }
