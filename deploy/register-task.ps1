# Registers a Windows scheduled task (current user, no admin needed) that runs
# start-pilot.ps1 one minute after sign-in and then every 15 minutes.
# Remove it with:  Unregister-ScheduledTask -TaskName "Weekly Reports" -Confirm:$false

$script = Join-Path $PSScriptRoot "start-pilot.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$atLogon.Delay = "PT1M"
$every15 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 15)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName "Weekly Reports" -Action $action `
    -Trigger $atLogon, $every15 -Settings $settings `
    -Description "Keeps your Worker's workers.dev address online" -Force | Out-Null
"Registered scheduled task 'Weekly Reports'."
