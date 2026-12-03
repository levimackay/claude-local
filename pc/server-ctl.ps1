<#
.SYNOPSIS
  One entry point for turning llama-server on and off from the Mac.

.DESCRIPTION
  Called over SSH by the Mac menu bar toggle (mac/ServerToggle) and usable by
  hand:

    ssh gamingpc pwsh -NoProfile -File C:\llama\server-ctl.ps1 status
    ssh gamingpc pwsh -NoProfile -File C:\llama\server-ctl.ps1 on
    ssh gamingpc pwsh -NoProfile -File C:\llama\server-ctl.ps1 off

  Every command prints one line of JSON and nothing else:

    status -> {"ok":true,"state":"on|loading|off","game":null|"<exe>","model":null|"<alias>"}
    on     -> {"ok":true,"state":"loading|on"}  or  {"ok":false,"reason":"..."}
    off    -> {"ok":true,"state":"off"}

  "on" refuses while a game is running, so the server never takes VRAM out
  from under a match. "off" ends the scheduled task before killing the
  process; the task has RestartCount 3, so killing first would bring it back
  a minute later.
#>
param(
  [Parameter(Mandatory = $true, Position = 0)]
  [ValidateSet('status', 'on', 'off')]
  [string]$Command
)

$ErrorActionPreference = 'Stop'

$TaskName  = 'llama-server'
$HealthUrl = 'http://100.68.16.117:8080/health'
$PropsUrl  = 'http://100.68.16.117:8080/props'

$GameExeNames = @(
  'VALORANT-Win64-Shipping',
  'RainbowSix',
  'RainbowSix_Vulkan',
  'RainbowSix_BE'
)
$GamePathPattern = '\\steamapps\\common\\|\\Epic Games\\|\\XboxGames\\|\\Ubisoft Game Launcher\\games\\|\\EA Games\\|\\GOG Galaxy\\Games\\'
# Installed through Steam but always running and light on VRAM, so the path
# rule above would otherwise block the server all day.
$NotGameExeNames = @(
  'wallpaper32',
  'wallpaper64',
  'webwallpaper32',
  'ui32'
)

function Out-Json($obj) {
  $obj | ConvertTo-Json -Compress
}

function Get-RunningGame {
  foreach ($p in Get-Process -ErrorAction SilentlyContinue) {
    if ($GameExeNames -contains $p.ProcessName) { return $p.ProcessName }
    if ($NotGameExeNames -contains $p.ProcessName) { continue }
    $path = $null
    try { $path = $p.Path } catch { }
    if ($path -and $path -match $GamePathPattern) { return $p.ProcessName }
  }
  return $null
}

function Get-ServerState {
  $proc = Get-Process llama-server -ErrorAction SilentlyContinue
  if (-not $proc) { return 'off' }
  try {
    $r = Invoke-WebRequest -Uri $HealthUrl -TimeoutSec 3 -UseBasicParsing
    if ($r.StatusCode -eq 200) { return 'on' }
  } catch { }
  return 'loading'
}

function Get-ModelAlias {
  try {
    $p = Invoke-RestMethod -Uri $PropsUrl -TimeoutSec 3
    if ($p.model_alias) { return [string]$p.model_alias }
  } catch { }
  return $null
}

switch ($Command) {
  'status' {
    $state = Get-ServerState
    $model = $null
    if ($state -eq 'on') { $model = Get-ModelAlias }
    Out-Json ([ordered]@{ ok = $true; state = $state; game = (Get-RunningGame); model = $model })
  }

  'on' {
    $game = Get-RunningGame
    if ($game) {
      Out-Json ([ordered]@{ ok = $false; reason = "game running: $game" })
      exit 2
    }
    $state = Get-ServerState
    if ($state -ne 'off') {
      Out-Json ([ordered]@{ ok = $true; state = $state })
      break
    }
    # AMD Chat holds ~0.8 GB of VRAM. With it open the model spills into
    # shared memory and prompt processing drops from ~1000 to ~250 tok/s.
    Get-Process AMDChat -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-ScheduledTask -TaskName $TaskName
    Out-Json ([ordered]@{ ok = $true; state = 'loading' })
  }

  'off' {
    try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction Stop } catch { }
    Get-Process llama-server -ErrorAction SilentlyContinue | Stop-Process -Force
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Process llama-server -ErrorAction SilentlyContinue) -and (Get-Date) -lt $deadline) {
      Start-Sleep -Milliseconds 250
    }
    if (Get-Process llama-server -ErrorAction SilentlyContinue) {
      Out-Json ([ordered]@{ ok = $false; reason = 'llama-server did not exit' })
      exit 1
    }
    Out-Json ([ordered]@{ ok = $true; state = 'off' })
  }
}
