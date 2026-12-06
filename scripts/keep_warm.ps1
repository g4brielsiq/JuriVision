<#
.SYNOPSIS
    Mantém o serviço Render + banco Neon aquecidos antes e durante a reunião (Plano A).
.EXAMPLE
    .\scripts\keep_warm.ps1 -Url "https://jurivision-api.onrender.com"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$Url,
    [int]$IntervalSeconds = 240
)

$target = $Url.TrimEnd("/") + "/health?db=1"
Write-Host "Iniciando aquecimento contínuo em $target a cada $IntervalSeconds s (Ctrl+C para encerrar)..." -ForegroundColor Cyan

while ($true) {
    $ts = Get-Date -Format "HH:mm:ss"
    try {
        $resp = Invoke-RestMethod -Uri $target -TimeoutSec 25
        Write-Host "[$ts] OK - status=$($resp.status) db=$($resp.database.ok) ($($resp.database.dialect))" -ForegroundColor Green
    } catch {
        Write-Host "[$ts] ALERTA - Falha no ping: $($_.Exception.Message)" -ForegroundColor Yellow
    }
    Start-Sleep -Seconds $IntervalSeconds
}
