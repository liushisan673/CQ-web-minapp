# 构建苍擎离线交付包（Windows Docker）
# 产物：dist-offline/cangqing-offline-<date>.zip
# 内容：cangqing 镜像 + PostgreSQL 镜像 + Qdrant 镜像 + compose + 安装脚本 + 环境模板
#
# 用法：
#   .\build_offline_package.ps1
#   .\build_offline_package.ps1 -OutDir D:\delivery\cangqing-offline
param(
  [string]$OutDir = "dist-offline",
  [string]$AppImage = "cangqing:latest",
  [string]$PgImage = "postgres:17-alpine",
  [string]$QdrantImage = "docker.m.daocloud.io/qdrant/qdrant:v1.12.4"
)

$ErrorActionPreference = "Stop"
$deploy = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$out = [IO.Path]::GetFullPath((Join-Path (Get-Location) $OutDir))
$images = Join-Path $out "images"
New-Item -ItemType Directory -Force -Path $images | Out-Null

# 知识库离线 ONNX 模型（docs/86）必须先随镜像构建进 Dockerfile；
# 这里做前置检查，避免交付缺少模型文件的镜像。
$modelFile = Join-Path $deploy "models\all-MiniLM-L6-v2\onnx\model.onnx"
$tokenizerFile = Join-Path $deploy "models\all-MiniLM-L6-v2\onnx\tokenizer.json"
if (-not (Test-Path $modelFile) -or -not (Test-Path $tokenizerFile)) {
  throw "缺少知识库离线模型资产：$($deploy)\models\all-MiniLM-L6-v2\onnx（需 model.onnx 与 tokenizer.json）"
}

Write-Output "检查镜像..."
foreach ($image in @($AppImage, $PgImage, $QdrantImage)) {
  docker image inspect $image *> $null
  if ($LASTEXITCODE -ne 0) {
    throw "缺少镜像 $image；请先 docker build / docker pull"
  }
}

Write-Output "导出镜像（可能较慢，GB 级）..."
$appTar = Join-Path $images "cangqing.tar"
$pgTar = Join-Path $images "postgres.tar"
$qdrantTar = Join-Path $images "qdrant.tar"
docker save -o $appTar $AppImage
docker save -o $pgTar $PgImage
docker save -o $qdrantTar $QdrantImage

Copy-Item (Join-Path $deploy "docker-compose.yml") $out
Copy-Item (Join-Path $deploy ".env.example") (Join-Path $out ".env.example")
Add-Content -Path (Join-Path $out ".env.example") -Encoding utf8 -Value @"

# 离线包内镜像 tag（与 images/*.tar 一致）
CQ_PG_IMAGE=$PgImage
CQ_QDRANT_IMAGE=$QdrantImage
"@

$install = @'
# 客户内网离线安装（Windows / Docker Desktop）
# 1) 解压 zip；2) 复制 .env.example 为 .env 并填写 CQ_MASTER_KEY/CQ_PG_PASSWORD/CQ_AUTH_USERS
# 3) 双击或在 PowerShell 运行本脚本
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
foreach ($tar in Get-ChildItem (Join-Path $root "images") -Filter "*.tar") {
  Write-Output "docker load $($tar.Name)"
  docker load -i $tar.FullName
}
if (-not (Test-Path (Join-Path $root ".env"))) {
  Copy-Item (Join-Path $root ".env.example") (Join-Path $root ".env")
  Write-Output "已生成 .env，请填写密钥/密码后重新运行本脚本。"
  exit 0
}
docker compose -f (Join-Path $root "docker-compose.yml") --profile base up -d --no-build
docker compose -f (Join-Path $root "docker-compose.yml") ps
'@
Set-Content -Path (Join-Path $out "install_offline.ps1") -Value $install -Encoding utf8

$licenseDir = Join-Path $out "license"
New-Item -ItemType Directory -Force -Path $licenseDir | Out-Null
Set-Content -Path (Join-Path $licenseDir "README.txt") -Encoding utf8 -Value @'
把正式 license.json 和 public_key.pem 放在本目录。
在 .env 中设置：
CQ_LICENSE_FILE=/app/license/license.json
CQ_LICENSE_PUBLIC_KEY=/app/license/public_key.pem
'@

$stamp = Get-Date -Format "yyyyMMdd-HHmm"
$zip = Join-Path (Split-Path $out -Parent) "cangqing-offline-$stamp.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path (Join-Path $out "*") -DestinationPath $zip -Force
Write-Output "完成: $zip"
Write-Output "包大小: $([math]::Round((Get-Item $zip).Length / 1GB, 2)) GB"
