# Gera o executável Windows (sem console) em dist\Panda\Panda.exe
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

python -c "from kokoro_onnx import Kokoro; import espeakng_loader, phonemizer"
if ($LASTEXITCODE -ne 0) {
    throw 'Kokoro indisponível no ambiente de build. Instale o extra voice antes de compilar.'
}

Get-Process -Name Panda -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 400

python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name Panda `
    --paths src `
    --collect-submodules panda `
    --collect-all faster_whisper `
    --collect-all kokoro_onnx `
    --copy-metadata kokoro-onnx `
    --recursive-copy-metadata trafilatura `
    --collect-data trafilatura `
    --collect-data courlan `
    --collect-data htmldate `
    --collect-all espeakng_loader `
    --collect-all phonemizer `
    --collect-all sounddevice `
    --collect-all _sounddevice_data `
    --collect-submodules ctranslate2 `
    --collect-binaries ctranslate2 `
    --collect-binaries nvidia.cublas `
    --hidden-import win32com.client `
    --hidden-import win32api `
    --hidden-import win32gui `
    --hidden-import win32ui `
    --hidden-import win32clipboard `
    --hidden-import win32con `
    --hidden-import win32process `
    --hidden-import pywintypes `
    src/panda/gui_launcher.py

if ($LASTEXITCODE -ne 0) { throw 'Falha ao compilar o Panda.' }
Write-Host "Build concluído: $Root\dist\Panda\Panda.exe"
