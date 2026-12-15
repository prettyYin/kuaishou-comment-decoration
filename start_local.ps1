param([switch]$SkipLaunch)

$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$EnvFile = Join-Path $RepoRoot ".env"
$EnvExample = Join-Path $RepoRoot ".env.example"
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  跑红集团 · 快手运营综合工作台 - 本地一键启动脚本" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Check prerequisites
foreach ($cmd in @("uv", "npm")) {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
        Write-Host "[错误] 未检测到命令 '$cmd'，请先安装并配置到系统 PATH 后重试。" -ForegroundColor Red
        exit 1
    }
}

# 2. Ensure .env exists at repo root
if (-not (Test-Path $EnvFile)) {
    if (-not (Test-Path $EnvExample)) {
        Write-Host "[错误] 缺少 .env.example 模板文件：$EnvExample" -ForegroundColor Red
        exit 1
    }
    Copy-Item -Path $EnvExample -Destination $EnvFile
    Write-Host "[1/5] 已从 .env.example 初始化根目录 .env 文件。" -ForegroundColor Green
} else {
    Write-Host "[1/5] 检测到已有 .env 文件。" -ForegroundColor Green
}

# Ensure local runtime directories exist
New-Item -ItemType Directory -Force -Path (Join-Path $BackendDir "data") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $BackendDir "uploads") | Out-Null

# 3. Sync backend Python 3.12 environment via uv
Write-Host "[2/5] 正在同步后端依赖 (uv sync --python 3.12)..." -ForegroundColor Yellow
Push-Location $BackendDir
try {
    uv sync --python 3.12
    if ($LASTEXITCODE -ne 0) { throw "uv sync 失败 (exit=$LASTEXITCODE)" }

    # 4. Auto-generate persistent FERNET_KEY and JWT_SECRET_KEY if placeholders remain
    Write-Host "[3/5] 正在检查并持久化 .env 加密密钥..." -ForegroundColor Yellow
    $pyCode = @'
import os, pathlib, re, secrets
from cryptography.fernet import Fernet

env_path = pathlib.Path(os.environ["INIT_ENV_PATH"])
text = env_path.read_text(encoding="utf-8")
lines = text.splitlines()
changed = False

def upsert(lines_list, key, generator):
    global changed
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=\s*(.*)$")
    for idx, line in enumerate(lines_list):
        m = pattern.match(line)
        if m:
            val = m.group(1).strip().strip('"').strip("'")
            if not val or val.startswith("REPLACE_WITH_"):
                lines_list[idx] = f"{key}={generator()}"
                changed = True
            return
    lines_list.append(f"{key}={generator()}")
    changed = True

upsert(lines, "FERNET_KEY", lambda: Fernet.generate_key().decode())
upsert(lines, "JWT_SECRET_KEY", lambda: secrets.token_urlsafe(48))

if changed:
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("GENERATED_KEYS")
else:
    print("KEYS_OK")
'@
    $env:INIT_ENV_PATH = $EnvFile
    $keyStatus = $pyCode | uv run --python 3.12 python -
    $pyExit = $LASTEXITCODE
    Remove-Item Env:INIT_ENV_PATH -ErrorAction SilentlyContinue
    if ($pyExit -ne 0) { throw "密钥初始化脚本执行失败 (exit=$pyExit)" }
    if ($keyStatus -match "GENERATED_KEYS") {
        Write-Host "      已自动生成并持久化 FERNET_KEY 与 JWT_SECRET_KEY 到 .env。" -ForegroundColor Green
    } else {
        Write-Host "      .env 密钥配置已就绪。" -ForegroundColor Green
    }

    # 5. Run Alembic migrations
    Write-Host "[4/5] 正在执行数据库迁移 (alembic upgrade head)..." -ForegroundColor Yellow
    uv run --python 3.12 alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "alembic upgrade head 失败 (exit=$LASTEXITCODE)" }
} finally {
    Pop-Location
}

# 6. Ensure frontend dependencies
Write-Host "[5/5] 正在检查前端依赖..." -ForegroundColor Yellow
Push-Location $FrontendDir
try {
    if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
        Write-Host "      未检测到 node_modules，正在执行 npm install..." -ForegroundColor Yellow
        npm install
        if ($LASTEXITCODE -ne 0) { throw "npm install 失败 (exit=$LASTEXITCODE)" }
    } else {
        Write-Host "      frontend/node_modules 已存在。" -ForegroundColor Green
    }
} finally {
    Pop-Location
}

function Test-PortListening([int]$Port) {
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    return ($null -ne $conn)
}

if (-not $SkipLaunch) {
    Write-Host ""
    Write-Host "正在启动后端服务 (http://127.0.0.1:8000) 与前端服务 (http://127.0.0.1:5173)..." -ForegroundColor Cyan

    if (Test-PortListening 8000) {
        Write-Host "  [提示] 端口 8000 已在监听中，跳过重复启动后端。" -ForegroundColor Yellow
    } else {
        $backendScript = "`$Host.UI.RawUI.WindowTitle = 'Kuaishou Ops Backend (8000)'; uv run --python 3.12 uvicorn app.main:app --host 127.0.0.1 --port 8000"
        $backendEncoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($backendScript))
        Start-Process -FilePath "powershell.exe" -WorkingDirectory $BackendDir -ArgumentList @("-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $backendEncoded) | Out-Null
    }

    if (Test-PortListening 5173) {
        Write-Host "  [提示] 端口 5173 已在监听中，跳过重复启动前端。" -ForegroundColor Yellow
    } else {
        $frontendScript = "`$Host.UI.RawUI.WindowTitle = 'Kuaishou Ops Frontend (5173)'; npx vite --host 127.0.0.1 --port 5173"
        $frontendEncoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($frontendScript))
        Start-Process -FilePath "powershell.exe" -WorkingDirectory $FrontendDir -ArgumentList @("-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $frontendEncoded) | Out-Null
    }
} else {
    Write-Host ""
    Write-Host "[SkipLaunch] 已完成环境与数据库检查，跳过拉起新窗口。" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  服务启动指令已发送！" -ForegroundColor Green
Write-Host "  前端访问地址: http://127.0.0.1:5173" -ForegroundColor White
Write-Host "  后端 API 文档: http://127.0.0.1:8000/docs" -ForegroundColor White
Write-Host "  健康检查接口: http://127.0.0.1:8000/api/v1/health" -ForegroundColor White
Write-Host ""
Write-Host "  登录说明:" -ForegroundColor Yellow
Write-Host "  - 系统无自助注册，首次启动已自动初始化超级管理员账号。" -ForegroundColor White
Write-Host "  - 请使用根目录 .env 中配置的 INITIAL_ADMIN_USERNAME / INITIAL_ADMIN_PASSWORD 登录。" -ForegroundColor White
Write-Host "    (默认模板用户名: admin，请尽快在系统或 .env 中更新默认密码)" -ForegroundColor Gray
Write-Host "============================================================" -ForegroundColor Green
