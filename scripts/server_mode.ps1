# Server mode for the home desktop: it never sleeps on AC power, and the server and the tunnel start at boot
# (also after a Windows Update restart, with nobody signed in) and come back if they stop.
#   scripts\server_mode.bat            set it up (asks for administrator rights once)
#   scripts\server_mode.bat -Status    show the tasks and the power settings
#   scripts\server_mode.bat -Stop      stop the server and the tunnel
#   scripts\server_mode.bat -Start     start them again
#   scripts\server_mode.bat -Remove    remove the tasks (power settings stay)
#   scripts\server_mode.bat -DryRun    print what it would do, change nothing
#   scripts\server_mode.bat -DisableDiscreteGpu / -EnableDiscreteGpu   a laptop's second graphics chip (heat only)
# Windows Update is left on (security fixes): it restarts outside active hours (08-02) and the tasks bring
# everything back. A third task checks GitHub every 5 minutes and deploys new code by itself (scripts\auto_update.py).
# Tuning for an old PC that only serves: the server and the tunnel run at normal priority (the update task, which
# runs the tests, stays below normal), Defender scans at low priority and skips the Python environment's packages
# (real-time protection stays on), no Fast Startup, and Google's updater does not start by itself.
param([switch]$Remove, [switch]$Status, [switch]$Stop, [switch]$Start, [switch]$DryRun,
      [switch]$DisableDiscreteGpu, [switch]$EnableDiscreteGpu,
      [string]$TaskUser = "$env:USERDOMAIN\$env:USERNAME", [string]$Log = "")
$ErrorActionPreference = "Stop"
$Scripts = $PSScriptRoot
$Root = Split-Path $Scripts
$Tasks = [ordered]@{ "Live Translator Server" = "serve.bat"; "Live Translator Tunnel" = "tunnel_loop.bat";
                    "Live Translator Update" = "auto_update.bat" }
$UpdateTask = "Live Translator Update"   # every 5 minutes instead of at boot
$Power = [ordered]@{ "standby-timeout-ac" = 0; "hibernate-timeout-ac" = 0; "monitor-timeout-ac" = 10 }
$Port = 8000
# Task Scheduler's default 7 is "below normal": a Defender scan or an update would take the CPU from the viewers
$Priority = @{ "Live Translator Server" = 4; "Live Translator Tunnel" = 4; "Live Translator Update" = 7 }
$ActiveHours = @{ Start = 8; End = 2 }   # restarts for updates happen between 02:00 and 08:00
$WUSettings = "HKLM:\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings"
$PowerKey = "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power"

function Set-ServerTuning {
    try {
        Set-MpPreference -EnableLowCpuPriority $true -ScanAvgCPULoadFactor 20 -ScanScheduleQuickScanTime 240
        Add-MpPreference -ExclusionPath (Join-Path $Root ".venv")
        "Defender: low-priority scans (CPU 20%, quick scan 04:00), skips $Root\.venv; real-time protection on"
    } catch { "[!] Defender: $($_.Exception.Message)" }
    Set-ItemProperty -Path $PowerKey -Name HiberbootEnabled -Value 0 -Type DWord
    "Fast Startup: off"
    if (-not (Test-Path $WUSettings)) { New-Item -Path $WUSettings -Force | Out-Null }
    Set-ItemProperty -Path $WUSettings -Name ActiveHoursStart -Value $ActiveHours.Start -Type DWord
    Set-ItemProperty -Path $WUSettings -Name ActiveHoursEnd -Value $ActiveHours.End -Type DWord
    "Windows Update active hours: {0:00}:00-{1:00}:00 (restarts only outside them)" -f $ActiveHours.Start, $ActiveHours.End
    foreach ($svc in "gupdate", "gupdatem") {
        if (Get-Service -Name $svc -ErrorAction SilentlyContinue) { Set-Service -Name $svc -StartupType Manual; "${svc}: manual" }
    }
}

function Set-DiscreteGpu([bool]$on) {
    $gpu = Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName -match "GeForce|Radeon" }
    if (-not $gpu) { "No second graphics chip found"; return }
    foreach ($g in $gpu) {
        if ($on) { Enable-PnpDevice -InstanceId $g.InstanceId -Confirm:$false } else { Disable-PnpDevice -InstanceId $g.InstanceId -Confirm:$false }
        "{0}: {1}" -f $g.FriendlyName, $(if ($on) { "on" } else { "off (the screen uses the built-in graphics)" })
    }
}

function Test-Admin {
    ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Show-Status {
    foreach ($name in $Tasks.Keys) {
        $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if ($t) { "{0,-24} {1} (runs as {2}, {3}, priority {4})" -f $name, $t.State, $t.Principal.UserId,
                  $t.Principal.LogonType, $t.Settings.Priority }
        else { "{0,-24} not set up" -f $name }
    }
    # The label is localized (Korean Windows does not say "Current AC Power Setting Index"): first line with AC
    powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE | Select-String "AC" | Select-Object -First 1 |
        ForEach-Object { "Sleep on AC power after: " + ([Convert]::ToInt32(($_ -split ': ')[-1].Trim(), 16) / 60) + " min (0 = never)" }
    $wu = Get-ItemProperty $WUSettings -ErrorAction SilentlyContinue
    "Windows Update active hours: {0}-{1}" -f $wu.ActiveHoursStart, $wu.ActiveHoursEnd
    "Fast Startup: " + $(if ((Get-ItemProperty $PowerKey -ErrorAction SilentlyContinue).HiberbootEnabled) { "on" } else { "off" })
    $mp = Get-MpPreference -ErrorAction SilentlyContinue
    if ($mp) { "Defender: low-priority scans {0}, scan CPU {1}%" -f $mp.EnableLowCpuPriority, $mp.ScanAvgCPULoadFactor }
}

function Stop-Server {
    foreach ($name in $Tasks.Keys) { Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue }
    # Whatever the tasks started (the server on the port, the tunnel with our config) must be gone before an update
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    Get-CimInstance Win32_Process -Filter "name='cloudflared.exe'" | Where-Object { $_.CommandLine -match 'translator\.yml' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    "Stopped the server and the tunnel"
}

function Invoke-Elevated([string[]]$switches) {
    # One UAC prompt. The tasks keep running as the person who started this, not as the administrator.
    $log = Join-Path $env:TEMP "live-translator-server-mode.txt"
    Remove-Item $log -ErrorAction SilentlyContinue
    $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"",
                 "-TaskUser", "`"$TaskUser`"", "-Log", "`"$log`"") + $switches
    try { $p = Start-Process powershell -Verb RunAs -ArgumentList $argList -Wait -PassThru }
    catch { Write-Host "[!] Administrator rights were not given, nothing changed."; exit 1 }
    if (Test-Path $log) { Get-Content $log }
    exit $p.ExitCode
}

# The elevated copy runs in Windows PowerShell 5.1: keep to Start-Transcript options that 5.1 has
if ($Log) { Start-Transcript -Path $Log | Out-Null }
try {
    if ($Status) { Show-Status; exit 0 }

    if ($DryRun) {
        "Would run as: $TaskUser (S4U: runs at boot without anyone signed in, no password stored)"
        foreach ($k in $Power.Keys) { "powercfg /change $k $($Power[$k])" }
        foreach ($name in $Tasks.Keys) {
            $when = if ($name -eq $UpdateTask) { "every 5 minutes" } else { "at startup (+30 s)" }
            "task '$name': $when -> cmd /c `"$Scripts\$($Tasks[$name])`" in $Root (priority $($Priority[$name]))"
        }
        "Defender: low-priority scans (CPU 20%, quick scan 04:00), exclusion $Root\.venv"
        "Fast Startup off; Windows Update active hours {0:00}-{1:00}; Google updater services manual" -f $ActiveHours.Start, $ActiveHours.End
        if ($DisableDiscreteGpu) { "Second graphics chip: off" } elseif ($EnableDiscreteGpu) { "Second graphics chip: on" }
        exit 0
    }

    if (-not (Test-Admin)) {
        $switches = @()
        if ($Remove) { $switches += "-Remove" }
        if ($Stop) { $switches += "-Stop" }
        if ($Start) { $switches += "-Start" }
        if ($DisableDiscreteGpu) { $switches += "-DisableDiscreteGpu" }
        if ($EnableDiscreteGpu) { $switches += "-EnableDiscreteGpu" }
        Invoke-Elevated $switches
    }

    if ($Stop) { Stop-Server; exit 0 }
    if ($Start) {
        foreach ($name in $Tasks.Keys) { if ($name -ne $UpdateTask) { Start-ScheduledTask -TaskName $name } }
        "Started the server and the tunnel"; exit 0
    }
    if ($Remove) {
        Stop-Server
        foreach ($name in $Tasks.Keys) {
            Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
            "Removed $name"
        }
        exit 0
    }

    # 1. Never sleep or hibernate on AC power; the screen may still turn off.
    foreach ($k in $Power.Keys) { powercfg /change $k $Power[$k] }
    "Power: no sleep, no hibernate on AC power (screen off after $($Power['monitor-timeout-ac']) min)"

    # 2. Start at boot; the .bat files loop, and the task restarts them if they die anyway.
    Stop-Server | Out-Null   # a server started by hand (run.bat) would hold the port
    $principal = New-ScheduledTaskPrincipal -UserId $TaskUser -LogonType S4U -RunLevel Limited
    foreach ($name in $Tasks.Keys) {
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
            -MultipleInstances IgnoreNew -Priority $Priority[$name]
        if ($name -eq $UpdateTask) {
            $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 5)
        } else {
            $trigger = New-ScheduledTaskTrigger -AtStartup
            $trigger.Delay = "PT30S"   # let the network come up first
        }
        $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$Scripts\$($Tasks[$name])`"" -WorkingDirectory $Root
        Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
            -Description "Live Translator ($Root). Remove with scripts\server_mode.bat -Remove" -Force | Out-Null
        if ($name -ne $UpdateTask) { Start-ScheduledTask -TaskName $name; "Started $name (and at every boot)" }
        else { "Registered $name (checks GitHub every 5 minutes)" }
    }

    # 3. An old PC that only serves: Defender, Fast Startup, update restarts, background updaters.
    Set-ServerTuning
    if ($DisableDiscreteGpu) { Set-DiscreteGpu $false } elseif ($EnableDiscreteGpu) { Set-DiscreteGpu $true }
    Show-Status
}
catch { Write-Host "[!] $($_.Exception.Message)"; exit 1 }
finally { if ($Log) { Stop-Transcript | Out-Null } }
