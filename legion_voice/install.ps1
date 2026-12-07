<#
.SYNOPSIS
    Installs PixelBro Voice Node (Slice 1) on the Lenovo Legion 5 (Windows 10/11).
.DESCRIPTION
    Creates an isolated Python 3.12 venv under %LOCALAPPDATA%\PixelBroVoice using uv
    (already installed by legion_worker, or installed automatically if missing),
    installs Faster-Whisper + CUDA 12 runtime libs + Kokoro-82M + Silero VAD,
    downloads Kokoro-82M model weights, and optionally pairs with PixelBro Brain.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File install.ps1
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File install.ps1 -Code ABCD-1234
#>
#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'PixelBroVoice'),
    [string]$ServerUrl = 'https://your-server.example:6969',
    [string]$Code = '',
    [switch]$CpuOnly
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvDir = Join-Path $InstallDir '.venv'
$PkgDst = Join-Path $InstallDir 'pixelbro_voice'
$PythonExe = Join-Path $VenvDir 'Scripts\python.exe'

Write-Host ''
Write-Host 'PixelBro Voice Node - Windows Install (Slice 1)' -ForegroundColor White
Write-Host "Install folder: $InstallDir"

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

# 1. Locate or install uv
$uvCandidates = @(
    'uv',
    "$env:USERPROFILE\.local\bin\uv.exe",
    "$env:LOCALAPPDATA\Microsoft\WinGet\Links\uv.exe",
    "$env:USERPROFILE\.cargo\bin\uv.exe"
)
$uv = $null
foreach ($c in $uvCandidates) {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if ($cmd) { $uv = $cmd.Source; break }
    if (Test-Path $c) { $uv = $c; break }
}
if (-not $uv) {
    Write-Host 'Installing uv...' -ForegroundColor Cyan
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -Command 'irm https://astral.sh/uv/install.ps1 | iex' | Out-Host
    $uv = "$env:USERPROFILE\.local\bin\uv.exe"
    if (-not (Test-Path $uv)) { throw 'Failed to locate uv after installation.' }
}
Write-Host "Using uv: $uv" -ForegroundColor Green

# 2. Create Python 3.12 virtual environment
if (-not (Test-Path $PythonExe)) {
    Write-Host 'Creating Python 3.12 virtual environment...' -ForegroundColor Cyan
    & $uv venv --python 3.12 $VenvDir | Out-Host
}

# 3. Copy package code
Write-Host 'Syncing pixelbro_voice package...' -ForegroundColor Cyan
if (Test-Path $PkgDst) { Remove-Item -Recurse -Force $PkgDst }
Copy-Item -Recurse -Force (Join-Path $Here 'pixelbro_voice') $PkgDst

# 4. Install dependencies
Write-Host 'Installing Python packages (Faster-Whisper, Kokoro-82M, Silero VAD, sounddevice)...' -ForegroundColor Cyan
& $uv pip install --python $PythonExe -r (Join-Path $Here 'requirements.txt') | Out-Host

# Optional CUDA 12 runtime wheels for RTX 5070 Faster-Whisper acceleration (no full CUDA toolkit needed)
$hasNvidia = [bool](Get-Command 'nvidia-smi' -ErrorAction SilentlyContinue)
if ($hasNvidia -and -not $CpuOnly) {
    Write-Host 'NVIDIA GPU detected: installing CUDA 12 runtime libraries for Faster-Whisper...' -ForegroundColor Cyan
    & $uv pip install --python $PythonExe nvidia-cublas-cu12 nvidia-cudnn-cu12 | Out-Host
}

# 5. Pre-download Kokoro-82M ONNX model & voice pack
Write-Host 'Ensuring Kokoro-82M model weights are downloaded...' -ForegroundColor Cyan
$env:PYTHONPATH = $InstallDir
$env:PIXELBRO_VOICE_DIR = $InstallDir
& $PythonExe -c "from pixelbro_voice.tts import ensure_kokoro_models; m, v = ensure_kokoro_models(); print('Ready:', m, v)" | Out-Host

# Migrate old default voice/speed/VAD settings (if untouched) to brisk conversational male preset
& $PythonExe -c "from pixelbro_voice import config; c = config.load(); changed = False
if c.get('tts_voice') == 'af_heart': c['tts_voice'] = 'am_michael'; c['tts_lang'] = 'en-us'; changed = True
if c.get('tts_speed') in (1.0, 1.05): c['tts_speed'] = 1.15; changed = True
if c.get('silence_ms') in (850, 1150): c['silence_ms'] = 650; changed = True
if changed: config.save(c); print('Updated config to conversational male preset (am_michael, speed=1.15, silence_ms=650)')" | Out-Host

# 6. Optional pairing
if ($Code) {
    Write-Host "Pairing with $ServerUrl..." -ForegroundColor Cyan
    & $PythonExe -m pixelbro_voice pair --code $Code --server $ServerUrl | Out-Host
}

Write-Host ''
Write-Host 'Install complete!' -ForegroundColor Green
Write-Host 'Next steps:'
if (-not $Code) {
    Write-Host "  1. Pair once using an 8-char code from PixelBro:"
    Write-Host "     .\run.ps1 pair --code XXXX-XXXX --server $ServerUrl"
}
Write-Host '  2. Test local Kokoro TTS:'
Write-Host '     .\run.ps1 test-tts "Hey, PixelBro voice node is online."'
Write-Host '  3. Test mic + Faster-Whisper:'
Write-Host '     .\run.ps1 test-mic'
Write-Host '  4. Run Slice 1 interactive voice loop:'
Write-Host '     .\run.ps1 run'
