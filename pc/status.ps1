<#
.SYNOPSIS
  Quick health check for the llama-server backend: GPU memory, whether port
  8080 is listening, the tail of the server log, and a live /health check.

.DESCRIPTION
  Run over SSH from the Mac as:
    ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\status.ps1"

  GPU is AMD (Radeon RX 9060 XT), not NVIDIA, so there is no nvidia-smi on
  this machine. GPU memory is read from the "GPU Adapter Memory" performance
  counters instead, which Windows exposes for any GPU vendor.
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

Write-Step "GPU"
Get-CimInstance Win32_VideoController | Select-Object Name, DriverVersion | Format-Table -AutoSize | Out-String | Write-Host

try {
  $dedicated = Get-Counter '\GPU Adapter Memory(*)\Dedicated Usage' -ErrorAction Stop
  $shared = Get-Counter '\GPU Adapter Memory(*)\Shared Usage' -ErrorAction Stop

  $dedicatedBytes = ($dedicated.CounterSamples | Measure-Object -Property CookedValue -Sum).Sum
  $sharedBytes = ($shared.CounterSamples | Measure-Object -Property CookedValue -Sum).Sum

  $dedicatedGB = [math]::Round($dedicatedBytes / 1GB, 2)
  $sharedGB = [math]::Round($sharedBytes / 1GB, 2)

  Write-Host "GPU dedicated memory in use: $dedicatedGB GB"
  Write-Host "GPU shared (system RAM) memory in use: $sharedGB GB"
} catch {
  Write-Warning "Could not read GPU Adapter Memory performance counters: $($_.Exception.Message)"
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
& curl.exe -s -m 5 -w "`nHTTP status: %{http_code}`n" $HealthUrl
if ($LASTEXITCODE -ne 0) {
  Write-Warning "curl.exe failed (exit $LASTEXITCODE) reaching $HealthUrl"
}
