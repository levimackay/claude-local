<#
nightshift-keepawake.ps1 - run by the nightshift-wake task at 00:55.

The task wakes the PC from sleep. After a timed wake with nobody at the
keyboard, Windows goes back to sleep within minutes, so this holds the PC
awake for the night shift: at least 15 minutes, then for as long as
llama-server is running, and never longer than 5 hours. When it exits, the
normal sleep timers apply again.
#>
Add-Type -Namespace NightShift -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);'
$Continuous = [uint32]2147483648
$SystemRequired = [uint32]1
[NightShift.Power]::SetThreadExecutionState($Continuous -bor $SystemRequired) | Out-Null
$start = Get-Date
while ((Get-Date) -lt $start.AddHours(5)) {
  $warmup = (Get-Date) -lt $start.AddMinutes(15)
  if (-not $warmup -and -not (Get-Process llama-server -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Seconds 30
}
[NightShift.Power]::SetThreadExecutionState($Continuous) | Out-Null
