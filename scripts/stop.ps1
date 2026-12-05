<#
  CropGuard 停止服务：只停止占用指定端口且命令行含 cropguard.early2 的进程。

  用法：
    stop.ps1            停止 8020 上的 CropGuard
    stop.ps1 -Port 8041 指定端口
    stop.ps1 -NoPause   不停顿（供脚本调用）
#>
param(
    [int]$Port = 8020,
    [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # 关闭 Invoke-WebRequest 的进度条噪音

function Say([string]$Text, [string]$Color = 'Gray') {
    Write-Host ("[CropGuard] " + $Text) -ForegroundColor $Color
}

$ids = @()
try {
    $ids = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop |
           Select-Object -ExpandProperty OwningProcess -Unique
} catch {
    $ids = @(netstat -ano | Select-String -Pattern ":$Port\s+.*LISTENING" | ForEach-Object {
        (($_.ToString().Trim() -split '\s+')[-1])
    } | Select-Object -Unique)
}
$ids = @($ids | Where-Object { $_ -and [int]$_ -gt 0 })

if ($ids.Count -eq 0) {
    Say "端口 $Port 没有监听进程，服务本来就没在运行。" 'Yellow'
    if (-not $NoPause) { Start-Sleep -Seconds 3 }
    exit 0
}

$stopped = 0
foreach ($procId in $ids) {
    $cmdline = ''
    try {
        $cmdline = (Get-CimInstance Win32_Process -Filter "ProcessId=$procId").CommandLine
    } catch {
        $cmdline = ''
    }
    if ($cmdline -match 'cropguard\.early2') {
        Stop-Process -Id $procId -Force
        $stopped++
        Say "已停止 CropGuard 进程 PID $procId。" 'Green'
    } else {
        Say "PID $procId 不是 CropGuard（$cmdline），已跳过，未做任何操作。" 'Red'
    }
}

if ($stopped -gt 0) {
    Start-Sleep -Milliseconds 800
    try {
        $left = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop
    } catch {
        $left = $null
    }
    if ($left) {
        Say "端口 $Port 仍有监听，请稍后重试或检查是否有多个实例。" 'Yellow'
    } else {
        Say "端口 $Port 已释放。" 'Green'
    }
}
if (-not $NoPause) { Start-Sleep -Seconds 3 }
exit 0
