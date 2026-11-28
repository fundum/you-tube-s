# Registers a Windows Task Scheduler job that runs auto_youtube.py 3 times a day (10 AM, 2 PM, 6 PM).
# Usage (from this folder):   .\setup_scheduler.ps1
# Optional:                   .\setup_scheduler.ps1 -Times "09:00","13:00","19:00" -RunWhenLoggedOff
#   -RunWhenLoggedOff uses an S4U logon so the job also runs when you're signed out.
#   It needs an elevated (Run as Administrator) PowerShell.

param(
    [string[]]$Times = @("10:00", "14:00", "18:00"),
    [string]$TaskName = "DailyYouTubeAutoUpload",
    [switch]$RunWhenLoggedOff
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonW = Join-Path $ProjectDir "venv\Scripts\pythonw.exe"
$Script = Join-Path $ProjectDir "auto_youtube.py"

if (-not (Test-Path $PythonW)) {
    throw "venv not found at $PythonW. Create it first:  python -m venv venv; .\venv\Scripts\pip install -r requirements.txt"
}
if (-not (Test-Path (Join-Path $ProjectDir "token.json"))) {
    Write-Warning "token.json not found. Run  .\venv\Scripts\python auto_youtube.py --auth-only  before the first scheduled run."
}

$action = New-ScheduledTaskAction -Execute $PythonW `
    -Argument "`"$Script`" --scheduled" `
    -WorkingDirectory $ProjectDir

$trigger = @($Times | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ })

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -WakeToRun `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 15)

$user = "$env:USERDOMAIN\$env:USERNAME"
if ($RunWhenLoggedOff) {
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
} else {
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal `
    -Description "Generates and uploads a YouTube Short at $($Times -join ', ') (auto_youtube.py)." -Force | Out-Null

$task = Get-ScheduledTask -TaskName $TaskName
$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Host "Registered '$TaskName' (state: $($task.State)). Next run: $($info.NextRunTime)" -ForegroundColor Green
Write-Host "Runs daily at $($Times -join ', '). A missed run (PC off/asleep) starts as soon as possible afterwards."
Write-Host "Test it now with:  Start-ScheduledTask -TaskName $TaskName   then check run.log"
