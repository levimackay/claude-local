<#
nightshift-gate.ps1 - the only thing the Pi's SSH key may run on this PC.

authorized_keys forces every login with that key through this script, so
the Pi can check the model server, start or stop it, and ask the PC to go
back to sleep, and nothing else. The same key may only forward a port to
the model server itself (permitopen in authorized_keys).

  status | on | off   passed to C:\llama\server-ctl.ps1
  sleep               sleeps the PC only if it was last woken by the
                      night shift timer or a wake-on-LAN packet in the past
                      4 hours, no game or pc-worker task is running, and the
                      console has been idle for at least $IdleMinutes minutes.
                      A PC that was already on stays on.
#>
$ErrorActionPreference = 'Stop'
$ServerCtl   = 'C:\llama\server-ctl.ps1'
$WorkerRun   = 'C:\Users\Levib\pc-worker\running'
$SleepTask   = 'nightshift-sleep'
$IdleMinutes = 20

function Out-Json($obj) { $obj | ConvertTo-Json -Compress }

function Get-AutoWakeSource {
  $ev = Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Power-Troubleshooter'; Id = 1 } -MaxEvents 1 -ErrorAction SilentlyContinue
  if (-not $ev -or $ev.TimeCreated -lt (Get-Date).AddHours(-4)) { return $null }
  if ($ev.Message -match 'Wake Source:\s*(.+)') {
    $src = $Matches[1].Trim()
    if ($src -match 'nightshift-wake|Ethernet|Magic Packet') { return $src }
  }
  return $null
}

function Get-ConsoleIdleMinutes {
  $lines = @(quser 2>$null)
  foreach ($line in $lines) {
    if ($line -notmatch '\bconsole\b') { continue }
    $cols = ($line.Trim() -replace '^>', '') -split '\s{2,}'
    if ($cols.Count -lt 5) { return 0 }
    $idle = $cols[4]
    if ($idle -in @('none', '.')) { return 0 }
    $days = 0
    if ($idle -match '^(\d+)\+(.*)$') { $days = [int]$Matches[1]; $idle = $Matches[2] }
    if ($idle -match '^(\d+):(\d+)$') { return $days * 1440 + [int]$Matches[1] * 60 + [int]$Matches[2] }
    if ($idle -match '^\d+$') { return $days * 1440 + [int]$idle }
    return 0
  }
  return [int]::MaxValue
}

$cmd = "$env:SSH_ORIGINAL_COMMAND".Trim()
switch ($cmd) {
  { $_ -in @('status', 'on', 'off') } {
    & pwsh -NoProfile -NonInteractive -File $ServerCtl $cmd
    exit $LASTEXITCODE
  }
  'sleep' {
    if (-not (Get-AutoWakeSource)) { Out-Json ([ordered]@{ ok = $true; slept = $false; reason = 'PC was not woken by the night shift' }); exit 0 }
    $status = & pwsh -NoProfile -NonInteractive -File $ServerCtl status | ConvertFrom-Json
    if ($status.game) { Out-Json ([ordered]@{ ok = $true; slept = $false; reason = "game running: $($status.game)" }); exit 0 }
    if ((Test-Path $WorkerRun) -and (Get-ChildItem $WorkerRun -ErrorAction SilentlyContinue)) {
      Out-Json ([ordered]@{ ok = $true; slept = $false; reason = 'pc-worker task running' }); exit 0
    }
    $idle = Get-ConsoleIdleMinutes
    if ($idle -lt $IdleMinutes) {
      Out-Json ([ordered]@{ ok = $true; slept = $false; reason = "console idle only $idle min" }); exit 0
    }
    Start-ScheduledTask -TaskName $SleepTask
    Out-Json ([ordered]@{ ok = $true; slept = $true })
    exit 0
  }
  default {
    Out-Json ([ordered]@{ ok = $false; reason = 'not allowed' })
    exit 1
  }
}
