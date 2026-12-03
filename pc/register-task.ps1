<#
.SYNOPSIS
  Registers a Scheduled Task that launches run-qwen36.cmd at user logon, and
  opens a Windows Firewall rule for port 8080 restricted to the Tailscale
  CGNAT range. Idempotent: safe to re-run.

.DESCRIPTION
  Run over SSH from the Mac as an administrator:
    ssh <windows-host> "powershell -ExecutionPolicy Bypass -File C:\llama\register-task.ps1"

  Requires an elevated (Administrator) PowerShell session -- both
  New-ScheduledTask and New-NetFirewallRule need it. If run over SSH as a
  non-admin account, re-run from an elevated prompt on the PC itself, or
  set up the SSH session to log in as an admin account.
#>

[CmdletBinding()]
param(
  [string]$TaskName = 'llama-server',
  [string]$ScriptPath = 'C:\llama\run-qwen36.cmd',
  [string]$FirewallRuleName = 'llama-server-8080-tailscale',
  [int]$Port = 8080,
  [string]$AllowedRemoteRange = '100.64.0.0/10',
  # Off by default since 2026-08-19: llama-server holds ~15GB of VRAM while
  # idle and made games unplayable when it auto-started at logon. The task is
  # registered on demand only; start it with llama-resume.cmd or
  # Start-ScheduledTask. Pass -AtLogon to restore the old behaviour.
  [switch]$AtLogon
)

$ErrorActionPreference = 'Stop'

function Write-Step($msg) {
  Write-Host ""
  Write-Host "== $msg ==" -ForegroundColor Cyan
}

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
  Write-Warning "This script is not running elevated. Scheduled task and firewall rule creation will likely fail. Re-run from an Administrator PowerShell (or an SSH session logged in as an admin account)."
}

# ---------------------------------------------------------------------------
# Scheduled task
# ---------------------------------------------------------------------------
Write-Step "Registering scheduled task '$TaskName'"

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
  Write-Host "Task '$TaskName' already exists, unregistering before re-creating."
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

if (-not (Test-Path -LiteralPath $ScriptPath)) {
  Write-Warning "$ScriptPath does not exist yet. Registering the task anyway -- it will fail at logon until install-llama.ps1 has run and the script is in place."
}

# conhost --headless keeps the console window off the desktop when the task
# is started remotely while someone is using the PC.
$action = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\conhost.exe" -Argument "--headless cmd.exe /c $ScriptPath" -WorkingDirectory (Split-Path $ScriptPath -Parent)
$trigger = $null
if ($AtLogon) { $trigger = New-ScheduledTaskTrigger -AtLogOn }
$settings = New-ScheduledTaskSettingsSet `
  -Hidden `
  -RestartCount 3 `
  -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit (New-TimeSpan -Days 0) `
  -StartWhenAvailable

# Runs as whichever user is logged on (interactive token), matching "runs at
# logon" from the design spec -- not a service that runs with nobody logged
# in. Highest run level so it is not blocked by UAC virtualization.
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest

if ($trigger) {
  Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal | Out-Null
  Write-Host "Task '$TaskName' registered: runs $ScriptPath at logon for user $env:USERNAME, hidden window, restarts up to 3 times on failure with a 1 minute interval."
} else {
  Register-ScheduledTask -TaskName $TaskName -Action $action -Settings $settings -Principal $principal | Out-Null
  Write-Host "Task '$TaskName' registered on demand only (no logon trigger). Start it with llama-resume.cmd or Start-ScheduledTask -TaskName $TaskName; stop it with llama-pause.cmd before gaming."
}

# ---------------------------------------------------------------------------
# Firewall rule
# ---------------------------------------------------------------------------
Write-Step "Configuring firewall rule '$FirewallRuleName'"

$existingRule = Get-NetFirewallRule -DisplayName $FirewallRuleName -ErrorAction SilentlyContinue
if ($existingRule) {
  Write-Host "Firewall rule '$FirewallRuleName' already exists, removing before re-creating."
  Remove-NetFirewallRule -DisplayName $FirewallRuleName
}

New-NetFirewallRule `
  -DisplayName $FirewallRuleName `
  -Direction Inbound `
  -Protocol TCP `
  -LocalPort $Port `
  -RemoteAddress $AllowedRemoteRange `
  -Action Allow `
  -Profile Any | Out-Null

Write-Host "Firewall rule '$FirewallRuleName' created: allows inbound TCP $Port from $AllowedRemoteRange only (Tailscale CGNAT range)."

Write-Host ""
Write-Host "Done. The task is registered. Start it with llama-resume.cmd on the PC, or from PowerShell:" -ForegroundColor Green
Write-Host "  Start-ScheduledTask -TaskName '$TaskName'"
