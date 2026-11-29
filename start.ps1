<#
.SYNOPSIS
    本地 Windows 启动后端（uvicorn 单进程，可选单端口托管前端）。

.DESCRIPTION
    - 首次运行自动从 .env.example 生成 .env，并写入随机 JWT 密钥
    - 启动前检查：uv、发布包、ONNX 模型、Neo4j 口令与端口、目标端口占用
    - 前端 dist 存在时自动打开单端口托管（TCM_API_WEB_DIR）
    - 必须 --workers 1：进行中的轮次是进程内内存

.PARAMETER Port
    监听端口，默认 8000。

.PARAMETER Reload
    开发模式，改代码自动重载（单 worker，不带 --workers）。

.PARAMETER Sync
    启动前跑一次 uv sync（依赖变更后使用）。

.PARAMETER NoWeb
    不托管前端，只提供 /api。

.PARAMETER WebDir
    指定前端产物目录，覆盖 .env 与默认探测。

.PARAMETER BundleDir
    指定发布包目录，覆盖 .env（需含 manifest.json）。

.PARAMETER DataDir
    会话/应用 SQLite 目录，默认 ./var。

.EXAMPLE
    .\start.ps1

.EXAMPLE
    .\start.ps1 -Port 8010 -Reload

.EXAMPLE
    .\start.ps1 -BundleDir D:\workspace\src\tcm\tcm_experiments\dist\bundle-2026.11.29.4 -NoWeb
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [string]$BindHost = '127.0.0.1',
    [string]$DataDir = './var',
    [string]$BundleDir = '',
    [string]$WebDir = '',
    [switch]$NoWeb,
    [switch]$Reload,
    [switch]$Sync
)

$ErrorActionPreference = 'Stop'
# Test-NetConnection 会画进度条，启动日志里很难看
$ProgressPreference = 'SilentlyContinue'
$root = $PSScriptRoot
Set-Location $root

function Say  { param([string]$Message) Write-Host "[start] $Message" -ForegroundColor Cyan }
function Note { param([string]$Message) Write-Host "[start] $Message" -ForegroundColor Yellow }
function Halt { param([string]$Message) Write-Host "[start] $Message" -ForegroundColor Red; exit 1 }

function Read-DotEnv {
    param([string]$Path)
    $map = @{}
    foreach ($line in Get-Content -Path $Path) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
        $index = $trimmed.IndexOf('=')
        if ($index -lt 1) { continue }
        $key = $trimmed.Substring(0, $index).Trim()
        $value = $trimmed.Substring($index + 1).Trim()
        $map[$key] = $value
    }
    return $map
}

function Resolve-LocalPath {
    param([string]$Path)
    if (-not $Path) { return '' }
    if ([System.IO.Path]::IsPathRooted($Path)) { return $Path }
    return (Join-Path $root $Path)
}

# Test-NetConnection 会画进度条并可能卡几秒，这里用带超时的纯套接字探测。
# localhost 在 Windows 上常先解析到 ::1，而 Neo4j 默认只监听 IPv4，故本机名要三种都试。
function Test-Port {
    param([string]$TargetHost, [int]$TargetPort, [int]$TimeoutMs = 1000)
    $candidates = if ($TargetHost -in @('localhost', '127.0.0.1', '::1')) {
        @($TargetHost, '127.0.0.1', '::1') | Select-Object -Unique
    } else {
        @($TargetHost)
    }
    foreach ($candidate in $candidates) {
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $task = $client.ConnectAsync($candidate, $TargetPort)
            if ($task.Wait($TimeoutMs) -and $client.Connected) { return $true }
        } catch {
            # 换下一个候选地址
        } finally {
            $client.Dispose()
        }
    }
    return $false
}

# ---- 1. 依赖 ----
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Halt '未找到 uv。安装：winget install --id=astral-sh.uv -e'
}

# ---- 2. .env ----
$envPath = Join-Path $root '.env'
if (-not (Test-Path $envPath)) {
    $bytes = New-Object 'byte[]' 48
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $secret = -join ($bytes | ForEach-Object { $_.ToString('x2') })
    $template = Get-Content -Path (Join-Path $root '.env.example') -Raw
    $content = $template -replace '(?m)^# TCM_API_JWT_SECRET=\s*$', "TCM_API_JWT_SECRET=$secret"
    [System.IO.File]::WriteAllText($envPath, $content, (New-Object System.Text.UTF8Encoding($false)))
    Note "已生成 $envPath（含随机 JWT 密钥）"
    Note '启动前请确认：TCM_NEO4J_PASSWORD、TCM_BUNDLE_DIR，以及环境变量 DASHSCOPE_API_KEY（缺了也能起，只是对话返回 503）'
    Write-Host ''
}

$config = Read-DotEnv -Path $envPath

# 优先级与 pydantic-settings 一致：环境变量 > .env > 默认值
function Get-Setting {
    param([string]$Key, [string]$Default = '')
    $fromEnv = [Environment]::GetEnvironmentVariable($Key)
    if ($fromEnv) { return $fromEnv }
    if ($config.ContainsKey($Key) -and $config[$Key]) { return $config[$Key] }
    return $Default
}

# ---- 3. 前置检查 ----

# 密钥兜底：.env 存在但没写 TCM_API_JWT_SECRET（例如手抄 .env.example）时补一个。
# 不补的话后端会以「未配置 JWT 密钥」拒绝启动，报错不像配置问题。
$jwt = Get-Setting 'TCM_API_JWT_SECRET'
if (-not $jwt) {
    $bytes = New-Object 'byte[]' 48
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $jwt = -join ($bytes | ForEach-Object { $_.ToString('x2') })
    $lines = @(Get-Content -Path $envPath)
    if ($lines -match '^\s*#?\s*TCM_API_JWT_SECRET\s*=') {
        $lines = $lines -replace '^\s*#?\s*TCM_API_JWT_SECRET\s*=.*$', "TCM_API_JWT_SECRET=$jwt"
    } else {
        $lines += "TCM_API_JWT_SECRET=$jwt"
    }
    [System.IO.File]::WriteAllText($envPath, ($lines -join "`r`n") + "`r`n", (New-Object System.Text.UTF8Encoding($false)))
    Say '已生成 TCM_API_JWT_SECRET 并写回 .env'
}
$env:TCM_API_JWT_SECRET = $jwt

$bundle = if ($BundleDir) { $BundleDir } else { Get-Setting 'TCM_BUNDLE_DIR' '.\bundle' }
$bundlePath = Resolve-LocalPath $bundle
$bundleReady = Test-Path (Join-Path $bundlePath 'manifest.json')
if ($BundleDir) {
    # 命令行指定的包要显式写进环境，否则 .env 里的 ./bundle 会盖过它
    $env:TCM_BUNDLE_DIR = $bundlePath
}

$onnxPath = Get-Setting 'TCM_EMBED_ONNX_PATH' '.\artifacts\bge-small-zh-v1.5\model.onnx'
$onnx = Resolve-LocalPath $onnxPath
if (-not (Test-Path $onnx)) {
    Note "ONNX 模型不存在：$onnx"
    Note '需要先准备 artifacts（TCM_EMBED_ONNX_PATH），否则启动会在装配嵌入模型时失败'
}

$neo4jPassword = Get-Setting 'TCM_NEO4J_PASSWORD'
if (-not $neo4jPassword -or $neo4jPassword -eq 'change-me') {
    # 顺手兼容本机已有的 NEO4J_PASSWORD，省得再抄一遍
    $shared = [Environment]::GetEnvironmentVariable('NEO4J_PASSWORD')
    if ($shared) {
        $neo4jPassword = $shared
        $env:TCM_NEO4J_PASSWORD = $shared
        Say '使用环境变量 NEO4J_PASSWORD 作为 TCM_NEO4J_PASSWORD'
    }
}
if (-not $neo4jPassword -or $neo4jPassword -eq 'change-me') {
    Note 'TCM_NEO4J_PASSWORD 仍是占位值：改为真实口令（.env 或同名环境变量）后再启动'
}

$neo4jUri = Get-Setting 'TCM_NEO4J_URI' 'bolt://localhost:7687'
try {
    $neo4j = [uri]$neo4jUri
    if (-not (Test-Port -TargetHost $neo4j.Host -TargetPort $neo4j.Port)) {
        Note "Neo4j 未监听 $($neo4j.Host):$($neo4j.Port)，启动会失败"
    }
} catch {
    Note "无法解析 TCM_NEO4J_URI：$neo4jUri"
}

$apiKeyEnv = Get-Setting 'TCM_LLM_API_KEY_ENV' 'DASHSCOPE_API_KEY'
if (-not [Environment]::GetEnvironmentVariable($apiKeyEnv)) {
    Note "环境变量 $apiKeyEnv 未设置：服务仍会启动，但对话与病历生成返回 503"
}

$occupied = $null
try {
    $occupied = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop
} catch {
    $occupied = $null
}

# ---- 4. 硬性前置（提示都打完了再拦）----
if (-not $bundleReady) {
    Note "发布包里没有 manifest.json：$bundlePath"
    Halt '发布包是启动的硬依赖。用 -BundleDir 指定，或把 bundle-* 解压到 ./bundle 后重跑'
}
if ($occupied) {
    Halt "端口 $Port 已被占用（PID $($occupied[0].OwningProcess)）：换 -Port，或先停掉旧进程"
}

# ---- 5. 运行期环境变量 ----
if ($DataDir) { $env:TCM_API_DATA_DIR = $DataDir }

if (-not $NoWeb) {
    $web = if ($WebDir) { $WebDir } else { Get-Setting 'TCM_API_WEB_DIR' }
    if (-not $web) {
        # 前端与后端同级：tcm/tcm_backend/inference → tcm/tcm_frontend
        $candidate = [System.IO.Path]::GetFullPath((Join-Path $root '../../tcm_frontend/dist'))
        if (Test-Path (Join-Path $candidate 'index.html')) { $web = $candidate }
    }
    if ($web -and (Test-Path (Join-Path $web 'index.html'))) {
        $env:TCM_API_WEB_DIR = $web
        Say "单端口托管前端：$web"
    } elseif ($web) {
        Note "前端产物缺 index.html：$web（本次只提供 /api）"
    } else {
        Note '未找到前端产物：本次只提供 /api。要页面先 cd tcm_frontend && npm run build'
    }
}

# ---- 6. 依赖同步 ----
if ($Sync -or -not (Test-Path (Join-Path $root '.venv'))) {
    Say '同步依赖（uv sync）…'
    & uv sync
    if ($LASTEXITCODE -ne 0) { Halt 'uv sync 失败' }
}

# ---- 7. 启动 ----
# 用 `python -m uvicorn` 而非 `uvicorn` trampoline：.venv 被移动/复制后，
# Scripts 下的 *.exe 里记的脚本路径会失效（uv trampoline failed to canonicalize
# script path），而解释器本身是好的。python -m 不依赖 trampoline。
$uvicornArgs = @(
    'run', 'python', '-m', 'uvicorn', 'tcm_api.app:create_app',
    '--factory', '--host', $BindHost, '--port', "$Port"
)
if ($Reload) {
    $uvicornArgs += '--reload'
    Note '开发模式：改代码自动重载（单 worker）'
} else {
    $uvicornArgs += @('--workers', '1')
}

Say "启动：http://${BindHost}:$Port   （Ctrl+C 停止）"
Say "健康检查：http://${BindHost}:$Port/healthz    接口文档：http://${BindHost}:$Port/docs"
Write-Host ''

& uv @uvicornArgs
exit $LASTEXITCODE
