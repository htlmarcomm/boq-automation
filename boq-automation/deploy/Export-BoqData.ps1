# Packs the website's data on this PC into one file to upload to the Render disk:
#   the database (one consistent copy of boq.db) and the stored files (data\storage).
#   Settings and API keys are NOT included: on Render they are environment variables.
#   Nothing on this PC is changed.
#
# Run from PowerShell, in the boq-automation folder:
#   powershell -ExecutionPolicy Bypass -File deploy\Export-BoqData.ps1
# Output: %USERPROFILE%\boq-transfer\restore.tgz

$ErrorActionPreference = "Stop"
$root    = Split-Path -Parent $PSScriptRoot          # the boq-automation folder
$backend = Join-Path $root "backend"
$python  = Join-Path $backend ".venv\Scripts\python.exe"
$outDir  = Join-Path $env:USERPROFILE "boq-transfer"
$stage   = Join-Path $outDir "stage"
$archive = Join-Path $outDir "restore.tgz"

# 1. The local website must be stopped, or the copy could miss the last changes.
$listening = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
    Where-Object { $_.LocalPort -in 8000, 8080 }
if ($listening) {
    Write-Host "The website is still running on this PC (port $($listening[0].LocalPort))." -ForegroundColor Red
    Write-Host "Close the 'Start website' window (and any 'uvicorn' window), then run this again."
    exit 1
}
if (-not (Test-Path $python)) { Write-Host "Python not found at $python" -ForegroundColor Red; exit 1 }

if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force (Join-Path $stage "data") | Out-Null

# 2. Database: one consistent file (includes anything still in boq.db-wal).
Write-Host "Copying the database..." -ForegroundColor Cyan
& $python (Join-Path $PSScriptRoot "snapshot_db.py") (Join-Path $backend "data\boq.db") (Join-Path $stage "data\boq.db")
if ($LASTEXITCODE -ne 0) { Write-Host "Database copy failed; nothing was exported." -ForegroundColor Red; exit 1 }

# 3. Stored files (uploads, Item Master sources, Kytes templates, exports).
#    Reading them also downloads any OneDrive "online-only" files.
Write-Host "Copying stored files..." -ForegroundColor Cyan
robocopy (Join-Path $backend "data\storage") (Join-Path $stage "data\storage") /E /R:2 /W:2 /NFL /NDL /NJH /NP | Out-Host
if ($LASTEXITCODE -ge 8) { Write-Host "Copying files failed (robocopy code $LASTEXITCODE)." -ForegroundColor Red; exit 1 }

# 4. One archive, laid out as data/boq.db + data/storage/... (what render-start.sh expects).
Write-Host "Packing..." -ForegroundColor Cyan
if (Test-Path $archive) { Remove-Item -Force $archive }
tar -czf $archive -C $stage data
if ($LASTEXITCODE -ne 0) { Write-Host "Packing failed." -ForegroundColor Red; exit 1 }
Remove-Item -Recurse -Force $stage

$mb = [math]::Round((Get-Item $archive).Length / 1MB)
Write-Host ""
Write-Host "Ready: $archive ($mb MB)" -ForegroundColor Green
Write-Host "It contains user accounts and project data: upload it only to your own Render service."
Write-Host "Don't use the website on this PC after exporting, or the Render copy will fall behind."
