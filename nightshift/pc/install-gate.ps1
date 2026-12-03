<#
install-gate.ps1 - run once on the PC as an administrator.

Copies the gate next to server-ctl.ps1, registers the delayed sleep task the
gate triggers, and adds the Pi's public key to administrators_authorized_keys
locked to the gate. Re-running replaces the Pi's line instead of adding a
second one. Backs the key file up first.

  pwsh -File install-gate.ps1 -PubKey "ssh-ed25519 AAAA... pi-nightshift"
#>
param([Parameter(Mandatory = $true)][string]$PubKey)
$ErrorActionPreference = 'Stop'

Copy-Item -Force (Join-Path $PSScriptRoot 'nightshift-gate.ps1') 'C:\llama\nightshift-gate.ps1'
Copy-Item -Force (Join-Path $PSScriptRoot 'nightshift-keepawake.ps1') 'C:\llama\nightshift-keepawake.ps1'

# The gate returns before the PC sleeps, so the Pi gets its answer; this
# task waits 15 s and then suspends (hibernation is off, so this is sleep).
$action = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\cmd.exe" `
  -Argument '/c timeout /t 15 /nobreak >nul & rundll32.exe powrprof.dll,SetSuspendState 0,1,0'
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName 'nightshift-sleep' -Action $action -Principal $principal -Settings $settings -Force | Out-Null

# Wakes the PC from sleep at 00:55 so the Pi's 01:00 run finds it awake, and
# holds it awake while the model server runs. Wake timers must be allowed in
# the power plan (they are by default on AC).
$wakeAction = New-ScheduledTaskAction -Execute 'pwsh.exe' -Argument '-NoProfile -NonInteractive -File C:\llama\nightshift-keepawake.ps1'
$wakeTrigger = New-ScheduledTaskTrigger -Daily -At '00:55'
$wakeSettings = New-ScheduledTaskSettingsSet -WakeToRun -AllowStartIfOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 6)
Register-ScheduledTask -TaskName 'nightshift-wake' -Action $wakeAction -Trigger $wakeTrigger -Principal $principal -Settings $wakeSettings -Force | Out-Null

$keyFile = 'C:\ProgramData\ssh\administrators_authorized_keys'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
Copy-Item $keyFile "$keyFile.bak-$stamp"
$opts = 'command="pwsh -NoProfile -NonInteractive -File C:\llama\nightshift-gate.ps1",restrict,port-forwarding,permitopen="100.68.16.117:8080"'
$comment = ($PubKey -split '\s+')[-1]
$kept = @(Get-Content $keyFile | Where-Object { $_ -and ($_ -notmatch [regex]::Escape(" $comment") + '$') })
# Set-Content keeps the file's existing ACL, which sshd requires.
Set-Content -Path $keyFile -Value ($kept + "$opts $PubKey") -Encoding ascii
"installed gate, sleep task, and key '$comment' (backup $keyFile.bak-$stamp)"
