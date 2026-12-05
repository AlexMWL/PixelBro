<#
.SYNOPSIS
    Installs the PixelBro Worker on this PC, so PixelBro on the Mac can send it images, songs, coding and
    deep-reasoning jobs.

.DESCRIPTION
    Safe to run again (to repair or update): finished steps are skipped. Installs, for the current Windows user,
    what THIS PC's hardware can run (worker\pixelbro_worker\tiers.py profiles the GPU, memory and free disk first):
      - uv (Python manager) and a private Python 3.12 for the worker
      - PyTorch 2.7.1 for CUDA 12.8 (NVIDIA; supports RTX 50-series), or the CPU build on a PC without one
      - picture models for its tier (SDXL Turbo + the editing ControlNet on 8 GB+ cards, SD Turbo on 4-7 GB cards)
      - ACE-Step 1.5 with the song models for its tier (XL on 16 GB+ cards; none without a GPU)
      - Ollama and text models sized for it (14B on 16 GB+ cards, 7-8B on 8 GB, 3-4B on 4 GB, 1.5-3B without a GPU)
    Everything except Ollama goes in one folder (default %LOCALAPPDATA%\PixelBroWorker). Run setup.ps1 next.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File install.ps1
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File install.ps1 -SkipMusic -OllamaModels qwen2.5-coder:7b
#>
#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'PixelBroWorker'),
    [string[]]$OllamaModels = @(),  # empty: the models for this PC's tier
    [switch]$SkipMusic,
    [switch]$SkipImageModel,
    [switch]$SkipOllamaModels
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # Invoke-WebRequest is far faster without its progress bar
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $Here 'lib\common.ps1')

$WorkerVersion = '1.6.1'
$TorchVersion = '2.7.1'
$TorchIndex = 'https://download.pytorch.org/whl/cu128'
$AceCommit = 'ca1e85fe9430179831e6bc6be790c332190a3866'   # the ACE-Step version PixelBro on the Mac uses
$AceZip = "https://github.com/ace-step/ACE-Step-1.5/archive/$AceCommit.zip"
$Paths = Get-WorkerPaths $InstallDir

Write-Host ''
Write-Host 'PixelBro Worker - install (step 1 of 2)' -ForegroundColor White
Write-Host "Folder: $InstallDir"

# ---------------------------------------------------------------- 1. This PC
Write-Step 'Checking this PC'
if (-not [Environment]::Is64BitOperatingSystem) { Stop-WithError '64-bit Windows 10 or 11 is required.' }
if ([Environment]::OSVersion.Version.Major -lt 10) { Stop-WithError 'Windows 10 or 11 is required.' }

$smi = Find-Exe 'nvidia-smi' @("$env:SystemRoot\System32\nvidia-smi.exe", "$env:ProgramFiles\NVIDIA Corporation\NVSMI\nvidia-smi.exe")
$gpuLine = if ($smi) { (& $smi '--query-gpu=name,memory.total,driver_version' '--format=csv,noheader,nounits' | Select-Object -First 1) } else { $null }
if ($gpuLine) {
    $gpu = $gpuLine -split ',\s*'
    $gpuName = $gpu[0].Trim()
    $driver = $gpu[2].Trim()
    Write-Ok "$gpuName, $([math]::Round([double]$gpu[1] / 1024, 1)) GB, driver $driver"
    $driverMajor = 0
    [void][int]::TryParse(($driver -split '\.')[0], [ref]$driverMajor)
    if ($gpuName -match 'RTX 50' -and $driverMajor -lt 570) {
        Stop-WithError "RTX 50-series GPUs need NVIDIA driver 570 or newer (this PC has $driver). Update it and run this again."
    }
} else {
    Write-Note 'No NVIDIA GPU found: this PC joins as a text-only helper (backup chat). With an NVIDIA GPU, install its driver first and run this again to get pictures and songs too.'
}

$drive = (Split-Path -Qualifier $InstallDir).TrimEnd(':')
$freeGb = [math]::Round((Get-PSDrive -Name $drive).Free / 1GB, 1)
Write-Ok "$freeGb GB free on drive $($drive):"
if ($freeGb -lt 8) { Stop-WithError "At least 8 GB of free space is needed. Free some space on $($drive): or use -InstallDir on another drive." }

# ---------------------------------------------------------------- 2. Tools: uv and Ollama
Write-Step 'Installing tools (uv, Ollama)'
$winget = Find-Exe 'winget'
$uvCandidates = @("$env:USERPROFILE\.local\bin\uv.exe", "$env:LOCALAPPDATA\Microsoft\WinGet\Links\uv.exe", "$env:USERPROFILE\.cargo\bin\uv.exe")
$uv = Find-Exe 'uv' $uvCandidates
if (-not $uv -and $winget) {
    & $winget install --id astral-sh.uv -e --silent --accept-source-agreements --accept-package-agreements | Out-Host
    Update-SessionPath
    $uv = Find-Exe 'uv' $uvCandidates
}
if (-not $uv) {
    # uv's official installer (https://docs.astral.sh/uv/)
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -Command 'irm https://astral.sh/uv/install.ps1 | iex' | Out-Host
    Update-SessionPath
    $uv = Find-Exe 'uv' $uvCandidates
}
if (-not $uv) { Stop-WithError "Couldn't install uv. Check the internet connection and run this again." }
Write-Ok "uv: $uv"

$ollamaCandidates = @("$env:LOCALAPPDATA\Programs\Ollama\ollama.exe", "$env:ProgramFiles\Ollama\ollama.exe")
$ollama = Find-Exe 'ollama' $ollamaCandidates
if (-not $ollama -and $winget) {
    & $winget install --id Ollama.Ollama -e --silent --accept-source-agreements --accept-package-agreements | Out-Host
    Update-SessionPath
    $ollama = Find-Exe 'ollama' $ollamaCandidates
}
if (-not $ollama) {
    $setup = Join-Path $env:TEMP 'OllamaSetup.exe'
    Write-Ok 'Downloading Ollama from ollama.com...'
    Invoke-WebRequest -Uri 'https://ollama.com/download/OllamaSetup.exe' -OutFile $setup -UseBasicParsing
    Start-Process -FilePath $setup -ArgumentList @('/VERYSILENT', '/NORESTART', '/SUPPRESSMSGBOXES') -Wait
    Remove-Item -LiteralPath $setup -Force -ErrorAction SilentlyContinue
    Update-SessionPath
    $ollama = Find-Exe 'ollama' $ollamaCandidates
}
if (-not $ollama) { Stop-WithError "Couldn't install Ollama. Install it from https://ollama.com and run this again." }
Write-Ok "Ollama: $ollama"

# Flash attention and an 8-bit context cache let a 7-8B model keep a longer conversation inside 8 GB
$envChanged = $false
foreach ($pair in @(@('OLLAMA_FLASH_ATTENTION', '1'), @('OLLAMA_KV_CACHE_TYPE', 'q8_0'))) {
    if ([Environment]::GetEnvironmentVariable($pair[0], 'User') -ne $pair[1]) {
        [Environment]::SetEnvironmentVariable($pair[0], $pair[1], 'User')
        $envChanged = $true
    }
    Set-Item -Path "env:$($pair[0])" -Value $pair[1]
}

function Test-Ollama {
    try { Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/version' -TimeoutSec 3 | Out-Null; return $true } catch { return $false }
}
if ($envChanged -and (Test-Ollama)) {
    # Restart Ollama so it picks up the new settings
    Get-Process -Name 'ollama app', 'ollama' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}
if (-not (Test-Ollama)) {
    $tray = Join-Path (Split-Path -Parent $ollama) 'ollama app.exe'
    if (Test-Path -LiteralPath $tray) { Start-Process -FilePath $tray } else { Start-Process -FilePath $ollama -ArgumentList 'serve' -WindowStyle Hidden }
    $deadline = (Get-Date).AddSeconds(60)
    while (-not (Test-Ollama) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 2 }
}
if (Test-Ollama) { Write-Ok 'Ollama is running (it starts by itself when you sign in).' } else { Write-Note "Ollama isn't answering yet; the models are downloaded later." }

# ---------------------------------------------------------------- 3. The worker
Write-Step 'Installing the worker'
New-Item -ItemType Directory -Force -Path $Paths.App, $Paths.Logs | Out-Null
$wasRunning = Stop-Worker $Paths
$target = Join-Path $Paths.App 'pixelbro_worker'
if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
Copy-Item -Path (Join-Path $Here 'worker\pixelbro_worker') -Destination $Paths.App -Recurse -Force
Get-ChildItem -Path $target -Recurse -Force -Filter '__pycache__' -Directory | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
# Remote updates: PixelBro's server signs each one; this pins its public key (from the folder the server made, so
# only someone at this PC can ever change it). Updates signed with any other key are refused.
$keySrc = Join-Path $Here 'update_key.pub'
if (Test-Path -LiteralPath $keySrc) {
    Copy-Item -LiteralPath $keySrc -Destination (Join-Path $Paths.Home 'update_key.pub') -Force
    Write-Ok 'Remote updates from the server: on (its update key is pinned on this PC).'
} else {
    Write-Note 'Remote updates are off: the folder has no update_key.pub. Download a new installer from the server (Network > Add a device) and run it again.'
}

if (-not (Test-Path -LiteralPath $Paths.Python)) {
    Invoke-Checked $uv @('venv', '--python', '3.12', $Paths.Venv) 'Creating the Python environment'
}

# This PC's hardware tier decides everything below (tiers.py: standard library only, so it runs before any package)
Write-Step 'Profiling this PC'
$planText = (& $Paths.Python (Join-Path $target 'tiers.py') 'plan' "--dir=$InstallDir") -join "`n"
try { $plan = $planText | ConvertFrom-Json } catch { Stop-WithError "Couldn't profile this PC: $planText" }
if (-not $plan.ok) { Stop-WithError $plan.why }
Write-Ok "$($plan.label): $($plan.summary)"
Write-Ok "Downloads about $($plan.download_gb) GB for this tier."
if (@($plan.dropped).Count -gt 0) { Write-Note "Left out to fit the free space: $(@($plan.dropped) -join '; '). Free more space and run this again to add them." }
if (-not $plan.fits) { Stop-WithError "Not enough free space on $($drive): even for the smallest set ($($plan.download_gb) GB + 5 GB spare). Free some space or use -InstallDir on another drive." }
$ImageModels = @($plan.image)
$MusicModels = @($plan.music)
if ($OllamaModels.Count -eq 0) { $OllamaModels = @($plan.text.PSObject.Properties | ForEach-Object { $_.Value } | Sort-Object -Unique) }
if ($MusicModels.Count -eq 0) { $SkipMusic = $true }
if ($ImageModels.Count -eq 0) { $SkipImageModel = $true }

if ($plan.gpu_torch -eq 'cuda') {
    Write-Ok "PyTorch $TorchVersion for CUDA 12.8 (about 3 GB the first time)..."
    Invoke-Checked $uv @('pip', 'install', '--python', $Paths.Python, "torch==$TorchVersion", '--index-url', $TorchIndex) 'Installing PyTorch'
} else {
    Write-Ok "PyTorch $TorchVersion (CPU build)..."
    Invoke-Checked $uv @('pip', 'install', '--python', $Paths.Python, "torch==$TorchVersion", '--index-url', 'https://download.pytorch.org/whl/cpu') 'Installing PyTorch'
}
Invoke-Checked $uv @('pip', 'install', '--python', $Paths.Python, '-r', (Join-Path $Here 'worker\requirements.txt')) 'Installing the worker packages'

if ($plan.gpu_torch -eq 'cuda') {
    $self = Invoke-Worker $Paths @('selftest')
    try { $st = $self | ConvertFrom-Json } catch { $st = $null }
    if (-not $st -or -not $st.ok) {
        Stop-WithError "PyTorch can't use the GPU ($self). Update the NVIDIA driver, restart, and run this again."
    }
    Write-Ok "GPU check passed: $($st.gpu), compute $($st.compute), PyTorch $($st.torch)"
}

# ---------------------------------------------------------------- 4. Image model
if (-not $SkipImageModel) {
    foreach ($ImageModel in $ImageModels) {
        Write-Step "Downloading the image model ($ImageModel)"
        $dl = Invoke-Worker $Paths @('download-image', $ImageModel)
        if ($script:WorkerExit -ne 0) { Stop-WithError "Downloading $ImageModel failed. Run this again to resume." }
        Write-Ok 'Done.'
    }
    if ($plan.controlnet) {
        # Keeps picture edits ("colour this in", "make it night") on the original's lines. Optional: edits still work
        # without it, just less precisely, so a failed download doesn't stop the install.
        Write-Step 'Downloading the picture-editing ControlNet (about 2.5 GB)'
        $dl = Invoke-Worker $Paths @('download-controlnet')
        if ($script:WorkerExit -ne 0) { Write-Note 'The ControlNet download failed; run the installer again later to retry.' }
        else { Write-Ok 'Done.' }
    }
}

# ---------------------------------------------------------------- 5. Music: ACE-Step 1.5
if (-not $SkipMusic) {
    Write-Step 'Installing ACE-Step 1.5 (songs)'
    $marker = Join-Path $Paths.Ace '.pixelbro-commit'
    $current = if (Test-Path -LiteralPath $marker) { (Get-Content -LiteralPath $marker -Raw).Trim() } else { '' }
    if ($current -ne $AceCommit) {
        $zip = Join-Path $env:TEMP "ace-step-$AceCommit.zip"
        $unpack = Join-Path $env:TEMP "ace-step-$AceCommit"
        Write-Ok 'Downloading ACE-Step from GitHub...'
        Invoke-WebRequest -Uri $AceZip -OutFile $zip -UseBasicParsing
        if (Test-Path -LiteralPath $unpack) { Remove-Item -LiteralPath $unpack -Recurse -Force }
        Expand-Archive -LiteralPath $zip -DestinationPath $unpack -Force
        $src = Get-ChildItem -LiteralPath $unpack -Directory | Select-Object -First 1
        # Keep downloaded models across updates
        $keep = Join-Path $InstallDir 'ace-checkpoints.keep'
        $checkpoints = Join-Path $Paths.Ace 'checkpoints'
        if (Test-Path -LiteralPath $checkpoints) { Move-Item -LiteralPath $checkpoints -Destination $keep -Force }
        if (Test-Path -LiteralPath $Paths.Ace) { Remove-Item -LiteralPath $Paths.Ace -Recurse -Force }
        Move-Item -LiteralPath $src.FullName -Destination $Paths.Ace
        if (Test-Path -LiteralPath $keep) { Move-Item -LiteralPath $keep -Destination $checkpoints -Force }
        Set-Content -LiteralPath $marker -Value $AceCommit -Encoding ASCII
        Remove-Item -LiteralPath $zip, $unpack -Recurse -Force -ErrorAction SilentlyContinue
    }
    Push-Location $Paths.Ace
    try {
        Write-Ok 'Installing its Python packages (several GB the first time)...'
        Invoke-Checked $uv @('sync', '--frozen') 'Installing ACE-Step'
        $aceDl = Join-Path $Paths.Ace '.venv\Scripts\acestep-download.exe'
        $env:ACESTEP_PROJECT_ROOT = $Paths.Ace
        Write-Ok "Downloading the music models for this tier ($($MusicModels -join ', '))..."
        Invoke-Checked $aceDl @() 'Downloading the main music model'
        if ($plan.planner) { Invoke-Checked $aceDl @('--model', $plan.planner, '--skip-main') "Downloading the $($plan.planner) planner" }
        foreach ($m in $MusicModels | Where-Object { $_ -ne 'acestep-v15-turbo' }) {
            Invoke-Checked $aceDl @('--model', $m, '--skip-main') "Downloading $m"
        }
    } finally {
        Pop-Location
    }
    Write-Ok 'Done.'
}

# ---------------------------------------------------------------- 6. Text models
if (-not $SkipOllamaModels -and $OllamaModels.Count -gt 0) {
    Write-Step 'Downloading text models for Ollama'
    if (-not (Test-Ollama)) { Stop-WithError "Ollama isn't running. Start it from the Start menu and run this again." }
    foreach ($m in $OllamaModels) {
        Write-Ok "$m..."
        Invoke-Checked $ollama @('pull', $m) "Downloading $m"
    }
}

# ---------------------------------------------------------------- 7. The pixelbro-worker command
Write-Step 'Adding the pixelbro-worker command'
Copy-Item -Path (Join-Path $Here 'pixelbro-worker.ps1'), (Join-Path $Here 'setup.ps1') -Destination $InstallDir -Force
New-Item -ItemType Directory -Force -Path (Join-Path $InstallDir 'lib') | Out-Null
Copy-Item -Path (Join-Path $Here 'lib\common.ps1') -Destination (Join-Path $InstallDir 'lib') -Force
Copy-Item -Path (Join-Path $Here 'worker\requirements.txt') -Destination $InstallDir -Force
$cmdFile = Join-Path $InstallDir 'pixelbro-worker.cmd'
Set-Content -LiteralPath $cmdFile -Encoding ASCII -Value "@powershell -NoProfile -ExecutionPolicy Bypass -File `"%~dp0pixelbro-worker.ps1`" %*"
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (-not (($userPath -split ';') -contains $InstallDir)) {
    [Environment]::SetEnvironmentVariable('Path', (@($userPath, $InstallDir) | Where-Object { $_ }) -join ';', 'User')
}
Write-Ok 'Open a new terminal and type: pixelbro-worker status'

@{ version = $WorkerVersion; ace_commit = $AceCommit; torch = $TorchVersion; tier = $plan.tier; installed = (Get-Date).ToString('s') } |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $InstallDir 'install.json') -Encoding UTF8

if ($wasRunning) { Start-Worker $Paths }
Write-Host ''
Write-Host 'Install finished. Next: setup.ps1 (pairing with the Mac, firewall, start at sign-in).' -ForegroundColor Green
exit 0
