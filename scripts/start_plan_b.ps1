<#
.SYNOPSIS
    Plano B de Emergência: sobe a aplicação unificada localmente (FastAPI + SPA buildado)
    conectada ao mesmo banco Neon (ou SQLite local com -UseLocalSqlite) e expõe HTTPS via Cloudflare Quick Tunnel.
#>
param(
    [switch]$UseLocalSqlite,
    [switch]$RebuildFrontend,
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

Write-Host "=== JuriVision — Ativação Rápida do PLANO B ===" -ForegroundColor Cyan

if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
    Write-Host "ERRO: 'cloudflared' não encontrado no PATH." -ForegroundColor Red
    Write-Host "Instale agora via PowerShell: winget install Cloudflare.cloudflared" -ForegroundColor Yellow
    exit 1
}

$distIndex = Join-Path $RepoRoot "frontend\dist\index.html"
if ($RebuildFrontend -or -not (Test-Path $distIndex)) {
    Write-Host "[1/3] Compilando frontend de produção (frontend/dist)..." -ForegroundColor Yellow
    Push-Location (Join-Path $RepoRoot "frontend")
    if (-not (Test-Path "node_modules")) { npm ci }
    npm run build
    Pop-Location
} else {
    Write-Host "[1/3] Usando build existente em frontend/dist." -ForegroundColor Green
}

$env:PYTHONPATH = (Join-Path $RepoRoot "backend")
$env:SERVE_FRONTEND_STATIC = "true"
$env:DEMO_REQUIRE_AUTH_FOR_READ = "true"
$env:ALLOW_QUERY_TOKEN = "false"
$env:ALLOW_EXTERNAL_OCR_PII = "false"
$env:CORS_ALLOW_ORIGIN_REGEX = '^https://[a-z0-9-]+\.trycloudflare\.com$'

if ($UseLocalSqlite) {
    Write-Host "[2/3] Modo contingência offline: usando SQLite local pré-populado." -ForegroundColor Yellow
    $env:DATABASE_URL = "sqlite:///./jurivision_local.sqlite3"
    $env:REQUIRE_PERSISTENT_DB = "false"
} else {
    Write-Host "[2/3] Conectando ao banco externo configurado (DATABASE_URL/.env)." -ForegroundColor Green
}

if (-not $env:JWT_SECRET_KEY) {
    $env:JWT_SECRET_KEY = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 48 | ForEach-Object { [char]$_ })
}

Write-Host "[3/3] Iniciando Uvicorn local na porta $Port e abrindo Cloudflare Quick Tunnel..." -ForegroundColor Green
$pyExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$serverProc = Start-Process -FilePath $pyExe -ArgumentList "-m", "uvicorn", "app.main:app", "--app-dir", "backend", "--host", "127.0.0.1", "--port", "$Port", "--workers", "1", "--proxy-headers" -PassThru -WindowStyle Minimized

Start-Sleep -Seconds 3
try {
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 10
    Write-Host "Servidor local respondendo: $($health.status)" -ForegroundColor Green
} catch {
    Write-Host "AVISO: Servidor ainda inicializando..." -ForegroundColor Yellow
}

Write-Host "Copie a URL https://*.trycloudflare.com exibida abaixo e compartilhe na reunião." -ForegroundColor Cyan
Write-Host "Pressione Ctrl+C para encerrar o túnel e o servidor local." -ForegroundColor Gray

try {
    & cloudflared tunnel --url "http://127.0.0.1:$Port"
} finally {
    if ($serverProc -and -not $serverProc.HasExited) {
        Stop-Process -Id $serverProc.Id -Force -ErrorAction SilentlyContinue
        Write-Host "Servidor Uvicorn encerrado." -ForegroundColor Gray
    }
}
