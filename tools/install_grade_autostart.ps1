param([string]$Executable = (Join-Path $PSScriptRoot '..\dist\ChatGPTTelegramBridge\ChatGPTTelegramBridge.exe'))
$ErrorActionPreference = 'Stop'
$gradeExecutable = (Resolve-Path -LiteralPath $Executable).Path
if ([IO.Path]::GetFileName($gradeExecutable) -ne 'ChatGPTTelegramBridge.exe') { throw 'Select the bridge executable.' }
$gradeUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$gradeAction = New-ScheduledTaskAction -Execute $gradeExecutable -Argument '--minimized --start-bot' -WorkingDirectory (Split-Path -Parent $gradeExecutable)
$gradeTrigger = New-ScheduledTaskTrigger -AtLogOn -User $gradeUser
$gradeSettings = New-ScheduledTaskSettingsSet -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$gradePrincipal = New-ScheduledTaskPrincipal -UserId $gradeUser -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'ChatGPTTelegramBridgeGradeMonitor' -Action $gradeAction -Trigger $gradeTrigger -Settings $gradeSettings -Principal $gradePrincipal -Description 'Telegram bridge and Grade Monitor; restart after process failure.' -Force | Out-Null
# Replace only this application's duplicate Run entry, never another program's.
Remove-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'ChatGPTTelegramBridge' -ErrorAction SilentlyContinue
Write-Output 'Autostart task installed for the current user; three retries after failure.'
