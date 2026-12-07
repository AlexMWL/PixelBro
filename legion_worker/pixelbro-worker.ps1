<#
.SYNOPSIS
    Manage the PixelBro Worker:  pixelbro-worker <command>

.DESCRIPTION
    status     is it running, what is it doing (default)
    open       start it if needed and open the dashboard (what the Start menu shortcut does)
    start      start it                     stop      stop it (the Mac does every job itself meanwhile)
    restart    stop and start               logs      follow the worker's log (Ctrl+C to quit)
    pause      stop taking jobs (for gaming) resume    take jobs again
    pairing    show the address and pairing code for the Mac
    new-code   make a new pairing code (the Mac must then pair again)
    uninstall  remove the worker, its models, firewall rules and sign-in task (Ollama stays)
#>
#Requires -Version 5.1
param(
    [Parameter(Position = 0)][string]$Command = 'status',
    [string]$InstallDir = ''
)

$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $Here 'lib\common.ps1')
if (-not $InstallDir) {
    $InstallDir = if (Test-Path -LiteralPath (Join-Path $Here 'app')) { $Here } else { Join-Path $env:LOCALAPPDATA 'PixelBroWorker' }
}
$Paths = Get-WorkerPaths $InstallDir
if ($Command -ne 'help' -and -not (Test-Path -LiteralPath $Paths.Python)) {
    Write-Host "The PixelBro Worker isn't installed in $InstallDir (run install.ps1 first)." -ForegroundColor Red
    exit 1
}

function Show-Status {
    $raw = Invoke-Worker $Paths @('status')
    $s = $null
    try { $s = $raw | ConvertFrom-Json } catch { }
    if (-not $s -or -not $s.running) {
        Write-Host 'PixelBro Worker: not running' -ForegroundColor Yellow
        if ($s -and $s.error) { Write-Host "  ($($s.error))" }
        Write-Host '  Start it with: pixelbro-worker start'
        return
    }
    $h = $s.health
    $state = if ($h.paused) { 'paused (not taking jobs)' } elseif ($h.busy) { "busy: $($h.busy.label)" } else { 'ready' }
    Write-Host "PixelBro Worker '$($h.name)' $($h.version): $state" -ForegroundColor Green
    if ($h.gpu.name) { Write-Host ("  GPU:    {0}, {1} GB free of {2} GB" -f $h.gpu.name, $h.gpu.vram_free_gb, $h.gpu.vram_total_gb) }
    Write-Host ("  Images: {0}" -f $(if ($h.image.model) { "loaded ($($h.image.model))" } else { 'ready (loads on demand)' }))
    Write-Host ("  Songs:  {0}" -f $(if (-not $h.music.ready) { 'ACE-Step not installed' } elseif ($h.music.running) { 'music engine running' } else { 'ready (starts on demand)' }))
    $models = @($h.ollama.models | ForEach-Object { $_.name }) -join ', '
    Write-Host ("  Text:   {0}" -f $(if ($h.ollama.ready) { "Ollama ($models)" } else { "Ollama isn't running" }))
    Write-Host "  Port:   $($s.port)"
}

switch ($Command.ToLower()) {
    'status' { Show-Status }
    { $_ -in @('open', 'ui', 'dashboard') } {
        if (-not (Get-WorkerProcessIds $Paths)) {
            Start-Worker $Paths
            Wait-WorkerReady $Paths 120 | Out-Null
        }
        $uiPort = 6970
        try { $c = Get-Content -LiteralPath $Paths.Config -Raw | ConvertFrom-Json; if ($c.ui_port) { $uiPort = [int]$c.ui_port } } catch { }
        Start-Process "http://127.0.0.1:$uiPort/"
    }
    'start' {
        Start-Worker $Paths
        if (Wait-WorkerReady $Paths 120) { Show-Status } else { Write-Host "Started, but it isn't answering yet. See: pixelbro-worker logs" -ForegroundColor Yellow }
    }
    'stop' {
        if (Stop-Worker $Paths) { Write-Host 'Stopped. The Mac does every job itself until it''s started again.' } else { Write-Host 'It wasn''t running.' }
    }
    'restart' {
        Stop-Worker $Paths | Out-Null
        Start-Worker $Paths
        if (Wait-WorkerReady $Paths 120) { Show-Status } else { Write-Host "Restarted, but it isn't answering yet. See: pixelbro-worker logs" -ForegroundColor Yellow }
    }
    'logs' {
        $log = Join-Path $Paths.Logs 'worker.log'
        if (-not (Test-Path -LiteralPath $log)) { Write-Host 'No log yet.'; break }
        Get-Content -LiteralPath $log -Tail 40 -Wait
    }
    'pause' { Invoke-Worker $Paths @('pause') | Write-Host }
    'resume' { Invoke-Worker $Paths @('resume') | Write-Host }
    'pairing' {
        $card = Join-Path $InstallDir 'pairing.txt'
        if (Test-Path -LiteralPath $card) { Get-Content -LiteralPath $card | Write-Host } else { Write-Host 'Run setup.ps1 to create the pairing code.' }
    }
    'new-code' {
        $answer = Read-Host 'Make a new pairing code? The Mac stops using this PC until you pair it again. [y/N]'
        if ($answer -notmatch '^(y|yes)$') { break }
        $setupScript = Join-Path $Here 'setup.ps1'
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $setupScript -InstallDir $InstallDir -NewPairingCode -NoFirewall -NoAutostart -NoPowerChange
    }
    'uninstall' {
        $answer = Read-Host "Remove the PixelBro Worker and everything in $InstallDir (models included)? [y/N]"
        if ($answer -notmatch '^(y|yes)$') { break }
        Stop-Worker $Paths | Out-Null
        foreach ($lnk in @((Join-Path ([Environment]::GetFolderPath('Programs')) 'PixelBro Worker.lnk'), (Join-Path ([Environment]::GetFolderPath('Desktop')) 'PixelBro Worker.lnk'))) {
            Remove-Item -LiteralPath $lnk -Force -ErrorAction SilentlyContinue
        }
        Invoke-Elevated "Unregister-ScheduledTask -TaskName '$script:TaskName' -Confirm:`$false -ErrorAction SilentlyContinue; Remove-NetFirewallRule -Group '$script:FirewallGroup' -ErrorAction SilentlyContinue" 'remove the firewall rules and the sign-in task' | Out-Null
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        [Environment]::SetEnvironmentVariable('Path', (($userPath -split ';') | Where-Object { $_ -and $_ -ne $InstallDir }) -join ';', 'User')
        Set-Location $env:USERPROFILE
        Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction Continue
        Write-Host 'Removed. Ollama and its models are still installed: remove them in Settings > Apps if you like.'
        Write-Host 'On the Mac, unpair it in PixelBro > Settings > Legion GPU helper.'
    }
    default { Get-Help $MyInvocation.MyCommand.Path -Detailed | Out-Host }
}
