<#
.SYNOPSIS
    Sets up the installed PixelBro Worker: pairing code, firewall, start at sign-in. Run after install.ps1.

.DESCRIPTION
    - Creates the worker's settings, its HTTPS certificate and a pairing code (kept unless -NewPairingCode).
    - Opens the worker's port in Windows Firewall for your local network only (or only for the Mac, with
      -MacAddress), and offers to set your home network to Private so the Mac can reach this PC.
    - Optionally keeps the PC from sleeping while it's plugged in (asked, or -KeepAwake).
    - Starts the worker now and every time you sign in to Windows (no window; it runs in the background).
    - Shows the address and pairing code to enter on the Mac (PixelBro > Settings > Legion GPU helper).
    Windows asks for administrator permission once (firewall, network and sign-in task).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File setup.ps1
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File setup.ps1 -MacAddress 192.168.1.20 -KeepAwake
#>
#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'PixelBroWorker'),
    [string]$Name = 'Legion',
    [ValidateRange(1024, 65535)][int]$Port = 6971,
    [string]$MacAddress = '',
    [switch]$NewPairingCode,
    [switch]$KeepAwake,
    [switch]$NoAutostart,
    [switch]$NoFirewall,
    [switch]$NoPowerChange
)

$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $Here 'lib\common.ps1')
$Paths = Get-WorkerPaths $InstallDir

# Made by PixelBro's server (Settings > Pixel Network > Add a device): join the network on its own, no typing
$JoinFile = Join-Path $Here 'join.json'
$Join = $null
if (Test-Path -LiteralPath $JoinFile) {
    try { $Join = Get-Content -LiteralPath $JoinFile -Raw | ConvertFrom-Json } catch { Write-Note "join.json couldn't be read: pairing by hand instead." }
    if ($Join -and $Name -eq 'Legion') { $Name = if ($Join.name) { "$($Join.name)" } else { $env:COMPUTERNAME } }
}

Write-Host ''
Write-Host 'PixelBro Worker - setup (step 2 of 2)' -ForegroundColor White

if (-not (Test-Path -LiteralPath $Paths.Python) -or -not (Test-Path -LiteralPath (Join-Path $Paths.App 'pixelbro_worker'))) {
    Stop-WithError "The worker isn't installed in $InstallDir. Run install.ps1 first."
}
if ($MacAddress -and -not ($MacAddress -as [ipaddress])) { Stop-WithError "-MacAddress must be an IP address, like 192.168.1.20." }

# ---------------------------------------------------------------- 1. Settings, certificate, pairing code
Write-Step 'Settings and pairing code'
$wasRunning = Stop-Worker $Paths
$initArgs = @('init', '--name', $Name, '--port', "$Port")
if ($NewPairingCode) { $initArgs += '--new-code' }
$raw = Invoke-Worker $Paths $initArgs
if ($script:WorkerExit -ne 0) { Stop-WithError "Couldn't create the worker's settings: $raw" }
$info = $raw | ConvertFrom-Json
Write-Ok "Name: $($info.name), port $($info.port)"
Write-Ok "Certificate fingerprint: $($info.fingerprint)"

# ---------------------------------------------------------------- 2. Network, firewall, power, sign-in task (one admin prompt)
$elevated = New-Object System.Collections.Generic.List[string]
$user = "$env:USERDOMAIN\$env:USERNAME"

if (-not $NoFirewall) {
    Write-Step 'Firewall'
    $remote = if ($MacAddress) { $MacAddress } else { 'LocalSubnet' }
    $basePython = "$(& $Paths.Python -c 'import sys; print(sys._base_executable)')".Trim()
    # Port rules for the worker's Python (the venv launcher and the interpreter it starts), local network only.
    # Any "block" rules Windows made earlier for these programs (a dismissed firewall pop-up) are removed: they
    # would override the allow rules.
    $programs = @($Paths.Python, $basePython) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Unique
    $elevated.Add("Remove-NetFirewallRule -Group '$script:FirewallGroup' -ErrorAction SilentlyContinue")
    foreach ($prog in $programs) {
        $p = $prog.Replace("'", "''")
        $elevated.Add("Get-NetFirewallApplicationFilter -Program '$p' -ErrorAction SilentlyContinue | Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { `$_.Action -eq 'Block' -and `$_.Direction -eq 'Inbound' } | Remove-NetFirewallRule -ErrorAction SilentlyContinue")
        $elevated.Add("New-NetFirewallRule -DisplayName 'PixelBro Worker (TCP $Port)' -Group '$script:FirewallGroup' -Description 'Lets PixelBro on the Mac send jobs to this PC.' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -RemoteAddress $remote -Program '$p' -Profile Private,Domain | Out-Null")
    }
    Write-Ok ("Port $Port will be open to " + $(if ($MacAddress) { "the Mac at $MacAddress only." } else { 'devices on your local network (the pairing code protects it).' }))

    $public = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object { $_.NetworkCategory -eq 'Public' -and $_.IPv4Connectivity -ne 'Disconnected' })
    foreach ($net in $public) {
        Write-Note "Your network '$($net.Name)' is set to Public, so Windows blocks other devices from reaching this PC."
        $answer = Read-Host "    Set '$($net.Name)' to Private (do this only for your home network)? [Y/n]"
        if ($answer -notmatch '^(n|no)$') {
            $elevated.Add("Set-NetConnectionProfile -InterfaceIndex $($net.InterfaceIndex) -NetworkCategory Private")
        } else {
            Write-Note 'Left as Public: the Mac won''t be able to reach this PC on that network.'
        }
    }
}

if (-not $KeepAwake -and -not $NoPowerChange) {
    Write-Host ''
    $answer = Read-Host '    Keep this PC awake while it''s plugged in, so the Mac can always use it? (the screen still turns off) [Y/n]'
    $KeepAwake = ($answer -notmatch '^(n|no)$')
}
if ($KeepAwake -and -not $NoPowerChange) {
    $elevated.Add('powercfg /change standby-timeout-ac 0')
    $elevated.Add('powercfg /change hibernate-timeout-ac 0')
}

if (-not $NoAutostart) {
    $exe = $Paths.PythonW.Replace("'", "''")
    $app = $Paths.App.Replace("'", "''")
    $elevated.Add(@"
`$action = New-ScheduledTaskAction -Execute '$exe' -Argument '-m pixelbro_worker' -WorkingDirectory '$app'
`$trigger = New-ScheduledTaskTrigger -AtLogOn -User '$user'
`$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
`$principal = New-ScheduledTaskPrincipal -UserId '$user' -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName '$script:TaskName' -Action `$action -Trigger `$trigger -Settings `$settings -Principal `$principal -Description 'PixelBro Worker: takes generation jobs from PixelBro on the Mac.' -Force | Out-Null
"@)
}

# Joining over Tailscale: the server reaches this PC at its 100.x address, which the local-network rule doesn't cover
if ($Join -and -not $NoFirewall) {
    $elevated.Add("New-NetFirewallRule -DisplayName 'PixelBro Worker (Tailscale)' -Group '$script:FirewallGroup' -Description 'Lets PixelBro''s server reach this PC over Tailscale.' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -RemoteAddress 100.64.0.0/10 -Profile Any | Out-Null")
}
if ($Join -and -not (Test-Path -LiteralPath "$env:ProgramFiles\Tailscale\tailscale.exe")) {
    Write-Step 'Installing Tailscale (how PixelBro''s server reaches this PC)'
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        & winget install --id Tailscale.Tailscale -e --silent --accept-package-agreements --accept-source-agreements | Out-Host
    } else {
        Write-Note 'winget is missing: install Tailscale from https://tailscale.com/download and run setup again.'
    }
}

if ($elevated.Count -gt 0) {
    Write-Step 'Applying system settings'
    $adminLog = Join-Path $Paths.Logs 'setup-admin.log'
    New-Item -ItemType Directory -Force -Path $Paths.Logs | Out-Null
    Remove-Item -LiteralPath $adminLog -Force -ErrorAction SilentlyContinue
    $ok = Invoke-Elevated ($elevated -join "`r`n") 'set up the firewall and start the worker when you sign in' $adminLog
    if ($ok) {
        Write-Ok 'Done.'
    } else {
        Write-Note 'Some system settings were not applied. Run setup.ps1 again to retry.'
        if (Test-Path -LiteralPath $adminLog) { Get-Content -LiteralPath $adminLog | ForEach-Object { Write-Note $_ } }
    }
}

# ---------------------------------------------------------------- 3. Start it
Write-Step 'Starting the worker'
Start-Worker $Paths
if (Wait-WorkerReady $Paths 120) {
    Write-Ok 'Running.'
} else {
    Write-Note "It didn't answer yet. Check: pixelbro-worker status, or the log in $($Paths.Logs)\worker.log"
}

# ---------------------------------------------------------------- 4. Shortcuts: the dashboard
# One click starts the worker if it's stopped and opens its dashboard (http://127.0.0.1:6970, this PC only)
try {
    $shell = New-Object -ComObject WScript.Shell
    $icon = Join-Path $Paths.App 'pixelbro_worker\pixelbro.ico'
    $script = Join-Path $InstallDir 'pixelbro-worker.ps1'
    foreach ($folder in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) {
        $lnk = $shell.CreateShortcut((Join-Path $folder 'PixelBro Worker.lnk'))
        $lnk.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
        $lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`" open"
        $lnk.WorkingDirectory = $InstallDir
        $lnk.Description = 'PixelBro Worker: dashboard, job history, pause and stop'
        if (Test-Path -LiteralPath $icon) { $lnk.IconLocation = "$icon,0" }
        $lnk.WindowStyle = 7
        $lnk.Save()
    }
    Write-Ok 'Added a "PixelBro Worker" shortcut to the Start menu and the desktop (opens the dashboard).'
} catch {
    Write-Note "Couldn't create the shortcuts: $($_.Exception.Message)"
}

# ---------------------------------------------------------------- 5. Join the Pixel Network (installer made by the server)
if ($Join) {
    Write-Step 'Joining the Pixel Network'
    $ts = "$env:ProgramFiles\Tailscale\tailscale.exe"
    if (Test-Path -LiteralPath $ts) {
        $tsIp = (& $ts ip -4 2>$null | Select-Object -First 1)
        if (-not $tsIp) {
            if ($Join.tailscale_authkey) {
                & $ts up --authkey "$($Join.tailscale_authkey)" --hostname ($env:COMPUTERNAME.ToLower()) | Out-Host
            } else {
                Write-Note 'Log this PC into your Tailscale account (the window that opens, or the tray icon), then wait here.'
                Start-Process $ts -ArgumentList 'login' -ErrorAction SilentlyContinue
            }
        }
    }
    $raw = Invoke-Worker $Paths @('join', $JoinFile)
    $res = $null
    try { $res = $raw | ConvertFrom-Json } catch { }
    if ($res -and $res.ok) {
        Remove-Item -LiteralPath $JoinFile -Force -ErrorAction SilentlyContinue  # one-time token: used up
        Write-Host ''
        Write-Host "  This PC joined the Pixel Network as '$($res.name)'. PixelBro's server can use it now." -ForegroundColor Green
        Write-Host ''
        exit 0
    }
    Write-Note "Couldn't join automatically: $(if ($res) { $res.error } else { $raw })"
    Write-Note 'You can still pair it by hand with the card below (Settings > Pixel Network on the server).'
}

# ---------------------------------------------------------------- 5b. Pairing card
$addresses = @(Get-LanAddresses)
$addrText = if ($addresses.Count -gt 0) {
    ($addresses | ForEach-Object { if ($Port -eq 6971) { $_ } else { "$($_):$Port" } }) -join '   or   '
} else { "(this PC's IP address)" + $(if ($Port -ne 6971) { ":$Port" } else { '' }) }
$card = @"

  ==============================================================
    Pair this PC in PixelBro on the Mac:
    Settings > Legion GPU helper

      PC address:    $addrText
      Pairing code:  $($info.code)
  ==============================================================

  Tip: give this PC a fixed address in your router (DHCP reservation)
  so the Mac always finds it at the same address.

  Dashboard (job history, live stats, pause, stop): the "PixelBro Worker"
  shortcut in the Start menu or on the desktop.
"@
Write-Host $card -ForegroundColor White
Set-Content -LiteralPath (Join-Path $InstallDir 'pairing.txt') -Value $card -Encoding UTF8
Write-Host "  (Saved in $InstallDir\pairing.txt. Show it again any time: pixelbro-worker pairing)"
exit 0
