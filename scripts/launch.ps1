<#
  CropGuard 一键启动：正式系统 / Quick Demo 快闪版

  服务进程为 early2（cropguard.early2.server），页面入口统一为 /：
    正式版    http://127.0.0.1:<Port>/
    识别直达  http://127.0.0.1:<Port>/#/diagnose

  用法（一般由根目录的 .cmd 调用，不用手敲）：
    launch.ps1 -Page formal      只开正式系统
    launch.ps1 -Page demo        只开识别直达页
    launch.ps1 -Page both        两个页面都开（默认）
  可选参数：-Port 8020  -NoBrowser  -NoPause

  说明
  ----
  - 已在运行（/api/health 通）时不会重复启动，只打开页面；
  - 端口被别的进程占用时直接报错退出，不会杀别人的进程；
  - 服务以隐藏进程常驻，日志写 logs\server.log 与 logs\server.err.log；
  - 停止服务用根目录 stop.cmd。
#>
param(
    [ValidateSet('formal', 'demo', 'both')]
    [string]$Page = 'both',
    [int]$Port = 8020,
    [switch]$NoBrowser,
    [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # 关闭 Invoke-WebRequest 的进度条噪音
# 无界面环境（自动化/远程）可设 CG_NO_BROWSER=1，跳过打开浏览器
if ($env:CG_NO_BROWSER -eq '1') { $NoBrowser = $true }
$Root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $Root 'cropguard\early2\server.py'))) {
    # 脚本被复制到别处时，回落到仓库默认位置
    $Root = 'D:\DSH\thesis\ASEAN-CropGuard'
}
Set-Location -LiteralPath $Root

$Base = "http://127.0.0.1:$Port"
$FormalUrl = "$Base/"
$DemoUrl = "$Base/#/diagnose"

function Say([string]$Text, [string]$Color = 'Gray') {
    Write-Host ("[CropGuard] " + $Text) -ForegroundColor $Color
}

function Test-Health {
    try {
        $r = Invoke-WebRequest -Uri "$Base/api/e2/health" -UseBasicParsing -TimeoutSec 5
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Open-Pages {
    if ($NoBrowser) { return }
    switch ($Page) {
        'formal' { Start-Process $FormalUrl }
        'demo' { Start-Process $DemoUrl }
        default {
            Start-Process $FormalUrl
            Start-Sleep -Milliseconds 700
            Start-Process $DemoUrl
        }
    }
}

function Show-Summary {
    Write-Host ''
    Say '服务地址（同一个服务，两个入口）' 'Green'
    Write-Host ("    正式版    " + $FormalUrl)
    Write-Host ("    识别直达  " + $DemoUrl)
    Write-Host ("    健康检查  " + $Base + "/api/e2/health")
    Write-Host  "    运行日志  logs\server.log"
    Write-Host  "    停止服务  双击 stop.cmd"
    Write-Host ''
    Say '首次识别要加载模型权重，约 3–8 秒；之后单张约 0.2–0.5 秒。' 'DarkGray'
}

function Finish([int]$Code) {
    if (-not $NoPause) { Start-Sleep -Seconds 4 }
    exit $Code
}

# 1) 选择解释器（优先 GPU 环境）
$Py = $null
foreach ($cand in @((Join-Path $Root '..\.venv_gpu\Scripts\python.exe'),
                    (Join-Path $Root '..\.venv\Scripts\python.exe'))) {
    if (Test-Path -LiteralPath $cand) {
        $Py = (Resolve-Path -LiteralPath $cand).Path
        break
    }
}
if (-not $Py) {
    Say '找不到虚拟环境解释器：..\.venv_gpu\Scripts\python.exe' 'Red'
    Say '请确认 D:\DSH\thesis\.venv_gpu 存在，或修改本脚本里的路径。' 'Red'
    Finish 1
}

# 2) 已经在跑：只开页面
if (Test-Health) {
    Say "服务已在 $Port 端口运行，不重复启动，直接打开页面。" 'Yellow'
    Open-Pages
    Show-Summary
    Finish 0
}

# 3) 端口被别的进程占用：不抢端口、不杀进程
$ownerId = 0
try {
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop |
            Select-Object -First 1
    if ($conn) { $ownerId = [int]$conn.OwningProcess }
} catch {
    $line = netstat -ano | Select-String -Pattern ":$Port\s" | Select-Object -First 1
    if ($line) {
        $parts = ($line.ToString().Trim() -split '\s+')
        $ownerId = [int]$parts[-1]
    }
}
if ($ownerId -gt 0) {
    Say "端口 $Port 已被进程 $ownerId 占用，且健康检查不通（不是 CropGuard）。" 'Red'
    Say '请先在根目录运行 stop.cmd，或改用 -Port 指定其它端口。' 'Red'
    Finish 1
}

# 4) 启动服务
# 本地 LLM 配置（.env.llm 已被 .gitignore 排除；不存在则保持规则/环境变量模式）
$envFile = Join-Path $Root '.env.llm'
if (Test-Path -LiteralPath $envFile) {
    Get-Content -LiteralPath $envFile -Encoding UTF8 | ForEach-Object {
        if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$') {
            $name = $matches[1]
            $value = $matches[2].Trim().Trim('"').Trim("'")
            if ($name -and $value) { [Environment]::SetEnvironmentVariable($name, $value, 'Process') }
        }
    }
}

$env:TORCH_HOME = Join-Path $Root 'data\cache\torch'
$env:PYTHONIOENCODING = 'utf-8'
$logDir = Join-Path $Root 'logs'
if (-not (Test-Path -LiteralPath $logDir)) {
    New-Item -ItemType Directory -Path $logDir | Out-Null
}
$outLog = Join-Path $logDir 'server.log'
$errLog = Join-Path $logDir 'server.err.log'

Say "正在启动 uvicorn（$Py）…" 'Yellow'

# Windows PowerShell 5.1 的 Start-Process 在环境变量存在“同名不同大小写”时
# （例如 Git Bash / 代理软件同时导出 HTTPS_PROXY 与 https_proxy）
# 会抛“字典中的关键字已添加”。启动前按名称去重，只保留一个，值不变。
# 用 .NET 接口枚举：环境变量重复时 Get-ChildItem Env: 自身就会报错。
try {
    $envNames = @([System.Environment]::GetEnvironmentVariables().Keys)
    $envNames = $envNames | Sort-Object { $_.ToString() -cne $_.ToString().ToUpperInvariant() }
    $seenEnv = @{}
    foreach ($n in $envNames) {
        $key = $n.ToString().ToUpperInvariant()
        if ($seenEnv.ContainsKey($key)) {
            [System.Environment]::SetEnvironmentVariable($n.ToString(), $null, 'Process')
        } else {
            $seenEnv[$key] = $true
        }
    }
} catch {
    # 去重失败不影响主流程：多数机器上没有重复键
    Say '环境变量去重跳过（' + $_.Exception.Message + '）' 'DarkGray'
}

try {
    $proc = Start-Process -FilePath $Py `
        -ArgumentList @('-m', 'uvicorn', 'cropguard.early2.server:app',
                        '--host', '127.0.0.1', '--port', "$Port") `
        -WorkingDirectory $Root `
        -RedirectStandardOutput $outLog `
        -RedirectStandardError $errLog `
        -PassThru -WindowStyle Hidden
} catch {
    Say "无法创建服务进程：$($_.Exception.Message)" 'Red'
    Say '可手工启动：..\.venv_gpu\Scripts\python.exe -m uvicorn cropguard.early2.server:app --host 127.0.0.1 --port 8020' 'Red'
    Finish 1
}

$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Health) { $ready = $true; break }
}

if (-not $ready) {
    Say '启动失败：60 秒内健康检查未通过。' 'Red'
    if (Test-Path -LiteralPath $errLog) {
        Write-Host '--- logs\server.err.log（最后 20 行）---' -ForegroundColor DarkGray
        Get-Content -LiteralPath $errLog -Tail 20 | ForEach-Object { Write-Host ("  " + $_) }
        Write-Host '----------------------------------------' -ForegroundColor DarkGray
    }
    Finish 1
}

Say "启动成功（PID $($proc.Id)），设备与模型状态见 /api/e2/health。" 'Green'
Open-Pages
Show-Summary
Finish 0
