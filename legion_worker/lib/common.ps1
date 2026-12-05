# Shared helpers for the PixelBro Worker scripts (Windows PowerShell 5.1 and PowerShell 7).

$script:TaskName = 'PixelBro Worker'
$script:FirewallGroup = 'PixelBro Worker'

function Write-Step([string]$Text) {
    Write-Host ''
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function Write-Ok([string]$Text) {
    Write-Host "    $Text" -ForegroundColor Green
}

function Write-Note([string]$Text) {
    Write-Host "    $Text" -ForegroundColor Yellow
}

function Stop-WithError([string]$Text) {
    Write-Host ''
    Write-Host "!!  $Text" -ForegroundColor Red
    throw $Text
}

function Update-SessionPath {
    # Programs installed a moment ago are on the saved PATH, not yet on this window's
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = (@($machine, $user) | Where-Object { $_ }) -join ';'
}

function Find-Exe([string]$Name, [string[]]$Candidates = @()) {
    foreach ($c in $Candidates) {
        if ($c -and (Test-Path -LiteralPath $c -PathType Leaf)) { return $c }
    }
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    return $null
}

function Invoke-Checked([string]$Exe, [string[]]$Arguments, [string]$What) {
    # Native programs don't throw on failure: check their exit code. (Their stderr is never redirected, because
    # Windows PowerShell turns redirected stderr lines into errors.)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { Stop-WithError "$What failed (exit code $LASTEXITCODE)." }
}

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Invoke-Elevated([string]$ScriptText, [string]$Why, [string]$LogPath = '') {
    # Runs a block of PowerShell as administrator (one Windows "Allow changes?" prompt). Returns $true if it ran
    # without errors; any error is written to $LogPath (the window is hidden).
    Write-Note "Windows will ask for permission to $Why."
    $body = "`$ErrorActionPreference = 'Stop'`r`n"
    if ($LogPath) {
        $log = $LogPath.Replace("'", "''")
        $body += "try {`r`n$ScriptText`r`n} catch {`r`n(`$_ | Out-String) | Out-File -FilePath '$log' -Encoding UTF8`r`nexit 1`r`n}`r`n"
    } else {
        $body += $ScriptText
    }
    $bytes = [Text.Encoding]::Unicode.GetBytes($body)
    $encoded = [Convert]::ToBase64String($bytes)
    try {
        $p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -Wait -PassThru -WindowStyle Hidden `
            -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded)
        return ($p.ExitCode -eq 0)
    } catch {
        Write-Note "Skipped (permission wasn't given)."
        return $false
    }
}

function Get-WorkerPaths([string]$InstallDir) {
    $venv = Join-Path $InstallDir 'venv'
    return [pscustomobject]@{
        Home    = $InstallDir
        App     = Join-Path $InstallDir 'app'
        Venv    = $venv
        Python  = Join-Path $venv 'Scripts\python.exe'
        PythonW = Join-Path $venv 'Scripts\pythonw.exe'
        Ace     = Join-Path $InstallDir 'ACE-Step-1.5'
        Logs    = Join-Path $InstallDir 'logs'
        Config  = Join-Path $InstallDir 'config.json'
    }
}

function Invoke-Worker($Paths, [string[]]$Arguments) {
    # Runs `python -m pixelbro_worker <args>` and returns its standard output (text)
    Push-Location $Paths.App
    try {
        $out = & $Paths.Python -m pixelbro_worker @Arguments
        $script:WorkerExit = $LASTEXITCODE
        return ($out -join "`n")
    } finally {
        Pop-Location
    }
}

function Get-LanAddresses {
    # IPv4 addresses on adapters with a default gateway (the home network), skipping virtual adapters
    $list = @()
    try {
        $configs = Get-NetIPConfiguration -ErrorAction Stop | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' }
        foreach ($c in $configs) {
            if ($c.InterfaceAlias -match 'vEthernet|WSL|Hyper-V|VirtualBox|VMware|Loopback|Bluetooth') { continue }
            foreach ($a in $c.IPv4Address) {
                if ($a.IPAddress -notmatch '^(127\.|169\.254\.)') { $list += $a.IPAddress }
            }
        }
    } catch { }
    return $list
}

function Get-WorkerProcessIds($Paths) {
    $ids = @()
    foreach ($f in @('supervisor.pid', 'worker.pid')) {
        $file = Join-Path $Paths.Home $f
        if (Test-Path -LiteralPath $file) {
            $raw = (Get-Content -LiteralPath $file -ErrorAction SilentlyContinue | Select-Object -First 1)
            $procId = 0
            if ([int]::TryParse("$raw".Trim(), [ref]$procId) -and (Get-Process -Id $procId -ErrorAction SilentlyContinue)) { $ids += $procId }
        }
    }
    return $ids
}

function Stop-Worker($Paths) {
    $ids = Get-WorkerProcessIds $Paths
    if (-not $ids) { return $false }
    # The worker shuts itself down cleanly (stopping the music engine too) when this file appears
    New-Item -ItemType File -Force -Path (Join-Path $Paths.Home 'stop.flag') | Out-Null
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline -and (Get-WorkerProcessIds $Paths)) { Start-Sleep -Milliseconds 500 }
    foreach ($procId in (Get-WorkerProcessIds $Paths)) { Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue }
    Remove-Item -LiteralPath (Join-Path $Paths.Home 'stop.flag') -Force -ErrorAction SilentlyContinue
    return $true
}

function Start-Worker($Paths) {
    if (Get-WorkerProcessIds $Paths) { return }
    Remove-Item -LiteralPath (Join-Path $Paths.Home 'stop.flag') -Force -ErrorAction SilentlyContinue
    $task = Get-ScheduledTask -TaskName $script:TaskName -ErrorAction SilentlyContinue
    if ($task) {
        Start-ScheduledTask -TaskName $script:TaskName
    } else {
        Start-Process -FilePath $Paths.PythonW -ArgumentList @('-m', 'pixelbro_worker') -WorkingDirectory $Paths.App -WindowStyle Hidden
    }
}

function Wait-WorkerReady($Paths, [int]$Seconds = 90) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        Invoke-Worker $Paths @('status') | Out-Null
        if ($script:WorkerExit -eq 0) { return $true }
        Start-Sleep -Seconds 2
    }
    return $false
}
