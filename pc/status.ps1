<#
.SYNOPSIS
  Quick health check for the llama-server backend: GPU memory, whether port
  8080 is listening, the tail of the server log, and a live /health check.

.DESCRIPTION
  Run over SSH from the Mac as:
    ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\status.ps1"
#>

[CmdletBinding()]
param(
  [string]$LogFile = 'C:\llama\logs\server.log',
  [string]$HealthUrl = 'http://100.68.16.117:8080/health',
  [int]$Port = 8080
)

function Write-Step($msg) {
  Write-Host ""
  Write-Host "== $msg ==" -ForegroundColor Cyan
}

Write-Step "GPU memory (nvidia-smi)"
$nvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($nvidiaSmi) {
  & nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv
} else {
  Write-Warning "nvidia-smi not found on PATH."
}

Write-Step "Port $Port listening?"
$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
  Write-Host "Yes -- PID $($listener[0].OwningProcess) listening on port $Port" -ForegroundColor Green
  $proc = Get-Process -Id $listener[0].OwningProcess -ErrorAction SilentlyContinue
  if ($proc) {
    Write-Host "Process: $($proc.ProcessName) (PID $($proc.Id))"
  }
} else {
  Write-Host "No -- nothing is listening on port $Port" -ForegroundColor Yellow
}

Write-Step "Last 20 lines of $LogFile"
if (Test-Path -LiteralPath $LogFile) {
  Get-Content -LiteralPath $LogFile -Tail 20
} else {
  Write-Warning "$LogFile does not exist yet."
}

Write-Step "GET $HealthUrl"
try {
  $resp = Invoke-WebRequest -Uri $HealthUrl -TimeoutSec 5 -UseBasicParsing
  Write-Host "Status: $($resp.StatusCode)"
  Write-Host $resp.Content
} catch {
  Write-Warning "Health check failed: $($_.Exception.Message)"
}
