"""Offline Windows OCR. Images travel only through anonymous pipes."""

from __future__ import annotations

import io
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL import Image

# Windows PowerShell 5.1 supplies WinRT projections without extra Python wheels.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$engineType = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType=WindowsRuntime]
$resultType = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetGenericArguments().Count -eq 1 -and
    $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Wait-Operation($operation, $type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
    $task.GetAwaiter().GetResult()
}
$language = $engineType::AvailableRecognizerLanguages |
    Where-Object { $_.LanguageTag -eq 'pt-BR' } | Select-Object -First 1
if ($language) { $engine = $engineType::TryCreateFromLanguage($language) }
else { $engine = $engineType::TryCreateFromUserProfileLanguages() }
if (!$engine) { exit 1 }
$memory = [IO.MemoryStream]::new()
[Console]::OpenStandardInput().CopyTo($memory)
$memory.Position = 0
$stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($memory)
$decoder = Wait-Operation ($decoderType::CreateAsync($stream)) $decoderType
$bitmap = Wait-Operation ($decoder.GetSoftwareBitmapAsync()) $bitmapType
$result = Wait-Operation ($engine.RecognizeAsync($bitmap)) $resultType
foreach ($line in $result.Lines) { [Console]::WriteLine($line.Text) }
"""


def _windows_ocr(image: Image.Image) -> str:
    if os.name != "nt":
        return ""
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    png = io.BytesIO()
    image.convert("RGB").save(png, format="PNG", compress_level=1)
    result = subprocess.run(
        [str(exe), "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
        input=png.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=12, check=True,
    )
    return result.stdout.decode("utf-8-sig").replace("\r\n", "\n").strip()


def extract_text(image: Image.Image) -> tuple[str, bool]:
    """Return text and a readability heuristic. Windows exposes no confidence score."""
    try:
        text = _windows_ocr(image)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return "", False
    visible = [c for c in text if not c.isspace()]
    readable = sum(c.isalnum() for c in visible)
    return text, readable >= 5 and readable >= 0.5 * len(visible) and "\ufffd" not in text
