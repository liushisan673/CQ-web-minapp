# 苍擎直连进程启动脚本（Windows PowerShell；无 docker 环境的开发/验收）
# 用法：
#   .\dev_local.ps1 start
#   .\dev_local.ps1 stop
#   .\dev_local.ps1 status
# 依赖：Python ≥3.12，已建立含 pyproject 依赖的 venv，例如：
#   python -m venv .venv; .\.venv\Scripts\pip install -e .; pip install pytest
param(
  [ValidateSet("start", "stop", "status")]
  [string]$Action = "start",
  [string]$Python = "python",
  [int]$PortBase = 8000
)

$ErrorActionPreference = "Stop"
$product = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path   # products/cangqing
$repo = (Resolve-Path (Join-Path $product "..\..")).Path            # 工作区根（PYTHONPATH）
$service = Join-Path $product "service"                             # 产品服务 + 运行时
$runtime = Join-Path $repo ".runtime\cangqing"
$logs = Join-Path $runtime "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null

# 本机私密配置（CQ_DB_URL 等）放在 runtime/local.env；该目录已被 .gitignore 忽略。
# 已显式设置的环境变量优先，避免脚本覆盖临时测试/容器配置。
$localEnvFile = Join-Path $runtime "local.env"
if (Test-Path $localEnvFile) {
  Get-Content $localEnvFile -Encoding UTF8 | ForEach-Object {
    $line = $_.Trim()
    if (-not $line -or $line.StartsWith("#")) { return }
    $parts = $line -split '=', 2
    if ($parts.Count -ne 2) { return }
    $name = $parts[0].Trim()
    if ($name -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') { return }
    if (-not [Environment]::GetEnvironmentVariable($name)) {
      [Environment]::SetEnvironmentVariable($name, $parts[1].Trim(), "Process")
    }
  }
}

$keyFile = Join-Path $runtime "master.key"
if (-not $env:CQ_MASTER_KEY) {
  if (Test-Path $keyFile) {
    $env:CQ_MASTER_KEY = (Get-Content $keyFile -Raw).Trim()
  } else {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $env:CQ_MASTER_KEY = ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""
    Set-Content -Path $keyFile -Value $env:CQ_MASTER_KEY -Encoding ascii
  }
}

# 产品服务签发 Core JWT 与 Core 验签共用同一密钥（本地自动生成并持久化到 .runtime，不入库）。
$jwtSecretFile = Join-Path $runtime "aicore.jwt.secret"
if (-not $env:AICORE_JWT_SECRET) {
  if (Test-Path $jwtSecretFile) {
    $env:AICORE_JWT_SECRET = (Get-Content $jwtSecretFile -Raw).Trim()
  } else {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $env:AICORE_JWT_SECRET = ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""
    Set-Content -Path $jwtSecretFile -Value $env:AICORE_JWT_SECRET -Encoding ascii
  }
}
if (-not $env:CQ_TENANT_KEY) { $env:CQ_TENANT_KEY = "default" }

$env:PYTHONPATH = "$repo;$service"
$env:CQ_LOCAL = "1"
$env:PYTHONIOENCODING = "utf-8"
# W7：gateway 托管产品控制台，并把 /api/* 反代到产品服务。
if (-not $env:CQ_CONSOLE_DIST) {
  $env:CQ_CONSOLE_DIST = Join-Path $product "console\dist"
}
# kernel/channel 信任网关身份头（租户隔离），产品服务同理。
if (-not $env:CQ_TRUST_TENANT_HEADER) { $env:CQ_TRUST_TENANT_HEADER = "1" }
if (-not $env:CQ_TRUST_GATEWAY_HEADERS) { $env:CQ_TRUST_GATEWAY_HEADERS = "1" }
if (-not $env:CQ_DATA_DIR) { $env:CQ_DATA_DIR = Join-Path $runtime "data" }
# 知识库（docs/86）：本地 ONNX 模型 + Chroma 目录。
# 不再强制 CQ_KB_MODEL_DIR 指向旧 all-MiniLM（384 维），模型目录按控制台 Embedding 配置自动解析为
# deploy/models/<model>/onnx；如确需覆盖，请在 .runtime/cangqing/local.env 显式配置 CQ_KB_MODEL_DIR。
# 不再强制 CQ_CHROMA_DIR 指向 data/chroma：由 chroma_store 按 CQ_CHROMA_DIR > SQLite 同目录 chroma/ >
# CQ_DATA_DIR/chroma 解析（本地 SQLite 即 .runtime/cangqing/chroma），避免与历史索引目录分裂。
# 如确需覆盖，请在 .runtime/cangqing/local.env 显式配置 CQ_CHROMA_DIR。
# 显式传入 CQ_DB_URL（例如 postgresql://...）时必须保留；密码只走环境变量，
# 不写入本脚本。未设置时沿用 SQLite 默认库。
if (-not $env:CQ_DB_URL) {
  $env:CQ_DB_URL = "sqlite:///" + ((Join-Path $runtime "cangqing.db") -replace "\\", "/")
}
if (-not $env:CQ_LLM_PROVIDER) { $env:CQ_LLM_PROVIDER = "db" }
if (-not $env:CQ_LLM_REASONING_EFFORT) { $env:CQ_LLM_REASONING_EFFORT = "none" }
$env:CQ_KERNEL_URL = "http://127.0.0.1:$($PortBase + 1)"
$env:CQ_CHANNEL_URL = "http://127.0.0.1:$($PortBase + 2)"
$env:CQ_PRODUCT_URL = "http://127.0.0.1:$($PortBase + 101)"
if (-not $env:AICORE_URL) { $env:AICORE_URL = "http://127.0.0.1:$($PortBase + 100)" }
if (-not $env:AICORE_PORT) { $env:AICORE_PORT = "$($PortBase + 100)" }
# W9：产品服务进程内挂载 kernel/channel/gateway 认证，只启动 gateway + scheduler + product。
if (-not $env:CQ_RUNTIME_INPROCESS) { $env:CQ_RUNTIME_INPROCESS = "1" }
$inprocess = $env:CQ_RUNTIME_INPROCESS -ne "0"

if ($inprocess) {
  $components = [ordered]@{
    core = $PortBase + 100
    gateway = $PortBase
    scheduler = $PortBase + 4
    product = $PortBase + 101
  }
} else {
  $components = [ordered]@{
    core = $PortBase + 100
    gateway = $PortBase
    kernel = $PortBase + 1
    channel = $PortBase + 2
    connector = $PortBase + 3
    scheduler = $PortBase + 4
    product = $PortBase + 101
  }
}

# 产品服务 / Core 模块名与 legacy 组件不同，健康检查路径也不同。
$modules = @{
  core = "cangqing_product.runtime.services.core_server"
  product = "cangqing_product.bff"
}
$healthPaths = @{
  core = "/v1/health"
  product = "/health"
}

function Stop-Stack {
  foreach ($name in $components.Keys) {
    $pidFile = Join-Path $runtime "$name.pid"
    if (Test-Path $pidFile) {
      $processId = [int](Get-Content $pidFile -Raw)
      if (Get-Process -Id $processId -ErrorAction SilentlyContinue) {
        Stop-Process -Id $processId -Force
        Write-Output "stopped $name (pid $processId)"
      }
      Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
    }
  }
}

function Show-Status {
  foreach ($name in $components.Keys) {
    $port = $components[$name]
    $healthPath = if ($healthPaths.ContainsKey($name)) { $healthPaths[$name] } else { "/healthz" }
    $url = "http://127.0.0.1:$port$healthPath"
    try {
      $body = Invoke-RestMethod -Uri $url -TimeoutSec 5
      Write-Output ("{0,-10} {1}  {2}" -f $name, $body.status, $url)
    } catch {
      Write-Output ("{0,-10} unreachable  {1}" -f $name, $url)
    }
  }
}

if ($Action -eq "stop") { Stop-Stack; exit 0 }
if ($Action -eq "status") { Show-Status; exit 0 }

# start
New-Item -ItemType Directory -Force -Path $env:CQ_DATA_DIR | Out-Null
Push-Location $service
try {
  & $Python -m cangqing_product.runtime.storage.cli init
} finally { Pop-Location }

foreach ($name in $components.Keys) {
  $pidFile = Join-Path $runtime "$name.pid"
  if (Test-Path $pidFile) {
    $old = [int](Get-Content $pidFile -Raw)
    if (Get-Process -Id $old -ErrorAction SilentlyContinue) {
      Write-Output "$name already running (pid $old)"
      continue
    }
  }
  if ($name -eq "product") {
    # 产品服务：cangqing_product.bff，端口走 CANGQING_PRODUCT_PORT，工作目录为仓库根。
    $env:CANGQING_PRODUCT_HOST = "127.0.0.1"
    $env:CANGQING_PRODUCT_PORT = "$($components[$name])"
    $module = $modules[$name]
    $workDir = $repo
  } elseif ($name -eq "core") {
    # AI Core 组合根：cangqing_product.runtime.services.core_server，端口走 AICORE_PORT。
    $env:AICORE_HOST = "127.0.0.1"
    $env:AICORE_PORT = "$($components[$name])"
    $module = $modules[$name]
    $workDir = $service
  } else {
    $env:CQ_PORT = "$($components[$name])"
    $module = "cangqing_product.runtime.services"
    $workDir = $service
  }
  $arguments = if ($module -eq "cangqing_product.runtime.services") {
    @("-m", $module, $name)
  } else {
    @("-m", $module)
  }
  $p = Start-Process -FilePath $Python `
    -ArgumentList $arguments `
    -WorkingDirectory $workDir `
    -RedirectStandardOutput (Join-Path $logs "$name.out") `
    -RedirectStandardError (Join-Path $logs "$name.err") `
    -WindowStyle Hidden -PassThru
  Set-Content -Path $pidFile -Value $p.Id -Encoding ascii
  Write-Output "$name pid=$($p.Id) port=$($components[$name])"
}

Start-Sleep -Seconds 3
Show-Status
Write-Output "控制台：http://127.0.0.1:$PortBase/"
