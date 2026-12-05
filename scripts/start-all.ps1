<#
  CropGuard one-click launcher (called by the desktop shortcut).

  1) self-check Python, recognition weights, database, Spark runtime
  2) set Spark local-cluster parameters (local[4])
  3) start backend (FastAPI/uvicorn serves both the static frontend and the API)
  4) health check and print verifiable runtime facts
  5) open the formal page

  Usage:
    start-all.ps1
    start-all.ps1 -SkipSparkCheck
    start-all.ps1 -NoBrowser
    start-all.ps1 -Port 8020
#>
param(
    [int]$Port = 8020,
    [switch]$NoBrowser,
    [switch]$NoPause,
    [switch]$SkipSparkCheck
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($env:CG_NO_BROWSER -eq '1') { $NoBrowser = $true }

$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root
$Base = "http://127.0.0.1:$Port"

function Say([string]$Text, [string]$Color = 'Gray') {
    Write-Host ("[CropGuard] " + $Text) -ForegroundColor $Color
}
function Step([string]$Text) {
    Write-Host ''
    Write-Host ("== " + $Text + " ==") -ForegroundColor Cyan
}
function Fail([string]$Text) {
    Say $Text 'Red'
    if (-not $NoPause) { Read-Host 'Press Enter to exit' | Out-Null }
    exit 1
}

Say 'CropGuard - ASEAN crop disease recognition and early warning' 'Green'
Say ("Project root: " + $Root) 'DarkGray'

# ---------- 1) Python ----------
Step '1/5 Runtime self-check'
$Py = $null
foreach ($cand in @((Join-Path $Root '..\.venv_gpu\Scripts\python.exe'),
                    (Join-Path $Root '..\.venv\Scripts\python.exe'))) {
    if (Test-Path -LiteralPath $cand) { $Py = (Resolve-Path -LiteralPath $cand).Path; break }
}
if (-not $Py) { Fail 'Virtualenv not found: D:\DSH\thesis\.venv_gpu\Scripts\python.exe' }
Say ("Python: " + $Py) 'DarkGray'
& $Py -c "import sys, fastapi, torch; print('  python', sys.version.split()[0]); print('  torch', torch.__version__, 'cuda', torch.cuda.is_available())"
if ($LASTEXITCODE -ne 0) { Fail 'Python dependencies are incomplete (fastapi/torch).' }

# ---------- 2) Assets and database ----------
Step '2/5 Model and database self-check'
$assets = @(
    @('recognition weights', (Join-Path $Root 'models_v9\unified_v2\model.pt')),
    @('recognition classes', (Join-Path $Root 'models_v9\unified_v2\classes.json')),
    @('risk model',          (Join-Path $Root 'models_v10\forecast\risk_gbt.joblib')),
    @('main database',       (Join-Path $Root 'data_v9\app.db'))
)
$missing = @()
foreach ($a in $assets) {
    if (Test-Path -LiteralPath $a[1]) {
        Say ("  OK      " + $a[0] + "  " + $a[1]) 'DarkGray'
    } else {
        Say ("  MISSING " + $a[0] + "  " + $a[1]) 'Yellow'
        $missing += $a[0]
    }
}
if (($missing -contains 'recognition weights') -or ($missing -contains 'recognition classes')) {
    Fail 'Recognition assets are missing; image recognition cannot run.'
}
try {
    $fs = [System.IO.File]::Open((Join-Path $Root 'data_v9\app.db'), 'Open', 'ReadWrite', 'ReadWrite')
    $fs.Close()
    Say '  database is writable' 'DarkGray'
} catch {
    Fail ('Database is not writable: ' + $_.Exception.Message + ' (set CG_DB_PATH to a writable copy)')
}

# ---------- 3) Spark local cluster ----------
Step '3/5 Spark local cluster self-check'
$env:CG_SPARK_MASTER = 'local[4]'
$env:SPARK_LOCAL_IP = '127.0.0.1'
$env:PYTHONIOENCODING = 'utf-8'
$SparkPy = $env:CG_SPARK_PYTHON
if (-not $SparkPy) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $SparkPy = $cmd.Source }
}
if (-not $SparkPy) {
    Say '  No python with pyspark found; Spark batch is unavailable (main recognition/warning path is unaffected).' 'Yellow'
} else {
    $ver = & $SparkPy -c "import pyspark; print(pyspark.__version__)" 2>$null
    if ($LASTEXITCODE -eq 0) {
        Say ("  Spark " + $ver + "  master " + $env:CG_SPARK_MASTER + "  python " + $SparkPy) 'DarkGray'
        $java = (Get-Command java -ErrorAction SilentlyContinue).Source
        if ($java) { Say ("  Java  " + $java) 'DarkGray' } else { Say '  Java not found; Spark cannot run.' 'Yellow' }
        if (-not $SkipSparkCheck -and $java) {
            Say '  Running a local[2] smoke job (about 8 seconds)...' 'DarkGray'
            $t0 = Get-Date
            $oldEap = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try {
                & $SparkPy -c "from pyspark.sql import SparkSession; s=SparkSession.builder.master('local[2]').appName('cg-selfcheck').getOrCreate(); n=s.range(4).count(); s.stop(); print('SPARK_SELFCHECK_OK', n)" 2>&1 | Out-Null
                $ok = ($LASTEXITCODE -eq 0)
            } catch {
                $ok = $false
            } finally {
                $ErrorActionPreference = $oldEap
            }
            $sec = [int]((Get-Date) - $t0).TotalSeconds
            if ($ok) { Say ("  Spark self-check passed in " + $sec + " s") 'Green' }
            else { Say '  Spark self-check failed; batch jobs are unavailable, main path continues.' 'Yellow' }
        }
    } else {
        Say '  The python on PATH has no pyspark; set CG_SPARK_PYTHON to override.' 'Yellow'
    }
}

# ---------- 4) Start backend + frontend ----------
Step '4/5 Starting service (frontend + API in one process)'
$launch = Join-Path $PSScriptRoot 'launch.ps1'
$launchArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $launch, '-Page', 'formal', '-Port', "$Port", '-NoPause')
if ($NoBrowser) { $launchArgs += '-NoBrowser' }
& powershell @launchArgs
if ($LASTEXITCODE -ne 0) { Fail 'Service failed to start; see logs\server.err.log.' }

# ---------- 5) Health check ----------
Step '5/5 Health check'
$health = $null
for ($i = 0; $i -lt 20; $i++) {
    try {
        $health = Invoke-RestMethod -Uri "$Base/api/e2/health" -TimeoutSec 5
        break
    } catch { Start-Sleep -Milliseconds 500 }
}
if (-not $health) { Fail 'Health check failed.' }

Say ("  ok=" + $health.ok + "  axis=" + $health.axis_version + "  pid=" + $health.pid) 'Green'
Say ("  model_exported=" + $health.model_exported + "; db=" + $health.db + "; case_pipeline=" + $health.case_pipeline) 'DarkGray'
if ($health.forecast) {
    Say ("  forecast " + $health.forecast.mode + " / " + $health.forecast.model + " / " + $health.forecast.features + " features") 'DarkGray'
}
if ($health.spark) {
    Say ("  Spark " + $health.spark.master + " java=" + $health.spark.java + " (" + $health.spark.note + ")") 'DarkGray'
}
Write-Host ''
Say ("System ready: " + $Base + "/") 'Green'
Say 'Stop: Admin -> Service -> Stop service, or the desktop "CropGuard Stop" shortcut.' 'DarkGray'
if (-not $NoPause) {
    Write-Host ''
    Write-Host 'You can close this window; the service keeps running in the background.' -ForegroundColor DarkGray
    Start-Sleep -Seconds 5
}
exit 0
