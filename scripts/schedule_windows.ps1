# Run from the repo root in PowerShell:  .\scripts\schedule_windows.ps1
$root = (Resolve-Path "$PSScriptRoot\..").Path
$py = Join-Path $root ".venv\Scripts\python.exe"
$jobs = @(
  @{ Name = "jobpilot-morning"; Time = "08:30"; Args = "-m jobpilot run" },
  @{ Name = "jobpilot-evening"; Time = "19:30"; Args = "-m jobpilot run" },
  @{ Name = "jobpilot-digest";  Time = "22:00"; Args = "-m jobpilot digest --with-outreach" }
)
foreach ($j in $jobs) {
  $action  = New-ScheduledTaskAction -Execute $py -Argument $j.Args -WorkingDirectory $root
  $trigger = New-ScheduledTaskTrigger -Daily -At $j.Time
  $set     = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable
  Register-ScheduledTask -TaskName $j.Name -Action $action -Trigger $trigger -Settings $set -Force | Out-Null
  Write-Host "registered $($j.Name) at $($j.Time)"
}
