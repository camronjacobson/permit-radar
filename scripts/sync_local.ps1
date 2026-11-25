# Permit Radar: bring the local PostgreSQL database up to date.
#
# What it does, in order:
#   1. Starts PostgreSQL if it is not already running.
#   2. Pulls the latest data/permits.csv that the nightly GitHub job committed.
#   3. Loads it into PostgreSQL (new permits added, changed ones updated).
#
# Run it by hand:   powershell -ExecutionPolicy Bypass -File scripts\sync_local.ps1
# Or let Windows Task Scheduler run it each morning (see README).

$ErrorActionPreference = "Stop"
$Project = Split-Path -Parent $PSScriptRoot
$PgBin   = if ($env:PERMIT_RADAR_PG_BIN)  { $env:PERMIT_RADAR_PG_BIN }  else { "$env:USERPROFILE\pgsql\bin" }
$PgData  = if ($env:PERMIT_RADAR_PG_DATA) { $env:PERMIT_RADAR_PG_DATA } else { "$env:USERPROFILE\pgdata" }
$Log     = Join-Path $Project "sync_local.log"

function Write-Log($message) {
    $line = "{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $message
    Write-Output $line
    Add-Content -Path $Log -Value $line
}

Set-Location $Project

# 1. PostgreSQL running?
& "$PgBin\pg_ctl.exe" status -D $PgData *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Log "starting PostgreSQL"
    & "$PgBin\pg_ctl.exe" start -D $PgData -l (Join-Path $PgData "server.log") -w
}

# 2. Latest snapshot from GitHub (skipped if this folder has no remote yet).
if (git remote) {
    Write-Log "git pull"
    git pull --ff-only
} else {
    Write-Log "no GitHub remote yet; loading the local snapshot only"
}

# 3. Load.
& "$Project\.venv\Scripts\python.exe" -m permit_radar load-postgres 2>&1 |
    ForEach-Object { Write-Log $_ }
