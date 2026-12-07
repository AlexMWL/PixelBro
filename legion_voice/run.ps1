<#
.SYNOPSIS
    Launcher for PixelBro Voice Node on Windows.
.EXAMPLE
    .\run.ps1 run
    .\run.ps1 run --trigger vad
    .\run.ps1 pair --code ABCD-1234
    .\run.ps1 test-tts "Hello from PixelBro"
#>
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$VoiceArgs
)

$InstallDir = Join-Path $env:LOCALAPPDATA 'PixelBroVoice'
$PythonExe = Join-Path $InstallDir '.venv\Scripts\python.exe'
if (-not (Test-Path $PythonExe)) {
    Write-Error "PixelBro Voice Node is not installed yet. Run .\install.ps1 first."
    exit 1
}

if (-not $VoiceArgs -or $VoiceArgs.Count -eq 0) {
    $VoiceArgs = @('run')
}

$env:PYTHONPATH = $InstallDir
$env:PIXELBRO_VOICE_DIR = $InstallDir
& $PythonExe -m pixelbro_voice @VoiceArgs
exit $LASTEXITCODE
