"""Offline Windows OCR with optional spatial layout extraction.

Images travel only through anonymous pipes (never written to disk).
"""

from __future__ import annotations

import io
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from PIL import Image

# Windows PowerShell 5.1 supplies WinRT projections without extra Python wheels.
_SCRIPT_HEADER = r"""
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
"""

_SCRIPT = _SCRIPT_HEADER + "\nforeach ($line in $result.Lines) { [Console]::WriteLine($line.Text) }\n"

_LAYOUT_SCRIPT = _SCRIPT_HEADER + r"""
$lines = @()
foreach ($line in $result.Lines) {
    $words = @()
    foreach ($word in $line.Words) {
        $r = $word.BoundingRect
        $words += @{
            text = $word.Text
            x = [math]::Round($r.X)
            y = [math]::Round($r.Y)
            width = [math]::Round($r.Width)
            height = [math]::Round($r.Height)
        }
    }
    $lines += @{ text = $line.Text; words = $words }
}
@{ lines = $lines } | ConvertTo-Json -Depth 6 -Compress
"""


@dataclass(frozen=True)
class OCRBox:
    """Caixa delimitadora de uma palavra reconhecida (coordenadas relativas à imagem)."""

    text: str
    x: int
    y: int
    width: int
    height: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)

    def screen_rect(
        self,
        *,
        origin_x: int = 0,
        origin_y: int = 0,
        dpi_scale: float = 1.0,
    ) -> tuple[int, int, int, int]:
        """Converte a caixa para coordenadas globais de tela respeitando origem e escala DPI."""
        scale = dpi_scale if dpi_scale > 0 else 1.0
        return (
            origin_x + round(self.x / scale),
            origin_y + round(self.y / scale),
            max(1, round(self.width / scale)),
            max(1, round(self.height / scale)),
        )

    def screen_center(
        self,
        *,
        origin_x: int = 0,
        origin_y: int = 0,
        dpi_scale: float = 1.0,
    ) -> tuple[int, int]:
        sx, sy, sw, sh = self.screen_rect(origin_x=origin_x, origin_y=origin_y, dpi_scale=dpi_scale)
        return (sx + sw // 2, sy + sh // 2)


@dataclass(frozen=True)
class OCRLine:
    """Linha agrupada de OCR com retângulo delimitador combinado e palavras."""

    text: str
    x: int
    y: int
    width: int
    height: int
    words: tuple[OCRBox, ...] = ()

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)

    def screen_rect(
        self,
        *,
        origin_x: int = 0,
        origin_y: int = 0,
        dpi_scale: float = 1.0,
    ) -> tuple[int, int, int, int]:
        scale = dpi_scale if dpi_scale > 0 else 1.0
        return (
            origin_x + round(self.x / scale),
            origin_y + round(self.y / scale),
            max(1, round(self.width / scale)),
            max(1, round(self.height / scale)),
        )

    def screen_center(
        self,
        *,
        origin_x: int = 0,
        origin_y: int = 0,
        dpi_scale: float = 1.0,
    ) -> tuple[int, int]:
        sx, sy, sw, sh = self.screen_rect(origin_x=origin_x, origin_y=origin_y, dpi_scale=dpi_scale)
        return (sx + sw // 2, sy + sh // 2)


@dataclass(frozen=True)
class OCRLayout:
    """Resultado espacial do OCR com origem de captura e escala DPI."""

    lines: tuple[OCRLine, ...]
    text: str
    readable: bool
    origin_x: int = 0
    origin_y: int = 0
    dpi_scale: float = 1.0
    image_width: int = 0
    image_height: int = 0

    def to_compact_dict(self, *, max_lines: int = 40) -> dict[str, object]:
        return {
            "source": "ocr",
            "readable": self.readable,
            "origin": {"x": self.origin_x, "y": self.origin_y, "dpi_scale": self.dpi_scale},
            "lines": [
                {
                    "text": line.text,
                    "rect": {"x": line.x, "y": line.y, "width": line.width, "height": line.height},
                }
                for line in self.lines[:max_lines]
            ],
        }


def _is_readable(text: str) -> bool:
    visible = [c for c in text if not c.isspace()]
    readable = sum(c.isalnum() for c in visible)
    return readable >= 5 and readable >= 0.5 * len(visible) and "\ufffd" not in text


def _run_ps_ocr(image: Image.Image, script: str) -> str:
    if os.name != "nt":
        return ""
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    png = io.BytesIO()
    image.convert("RGB").save(png, format="PNG", compress_level=1)
    result = subprocess.run(
        [str(exe), "-NoProfile", "-NonInteractive", "-Command", script],
        input=png.getvalue(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=12,
        check=True,
    )
    return result.stdout.decode("utf-8-sig").replace("\r\n", "\n").strip()


def _windows_ocr(image: Image.Image) -> str:
    return _run_ps_ocr(image, _SCRIPT)


def _windows_ocr_layout(image: Image.Image) -> dict[str, object]:
    raw = _run_ps_ocr(image, _LAYOUT_SCRIPT)
    if not raw:
        return {"lines": []}
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {"lines": []}


def _parse_layout_payload(
    payload: dict[str, object],
    *,
    origin_x: int,
    origin_y: int,
    dpi_scale: float,
    image_width: int,
    image_height: int,
) -> OCRLayout:
    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list):
        raw_lines = []

    lines: list[OCRLine] = []
    texts: list[str] = []
    for item in raw_lines:
        if not isinstance(item, dict):
            continue
        line_text = str(item.get("text") or "").strip()
        raw_words = item.get("words")
        words: list[OCRBox] = []
        if isinstance(raw_words, list):
            for w in raw_words:
                if not isinstance(w, dict):
                    continue
                w_text = str(w.get("text") or "").strip()
                if not w_text:
                    continue
                words.append(
                    OCRBox(
                        text=w_text,
                        x=int(w.get("x") or 0),
                        y=int(w.get("y") or 0),
                        width=max(0, int(w.get("width") or 0)),
                        height=max(0, int(w.get("height") or 0)),
                    )
                )
        if not line_text and not words:
            continue
        if not line_text:
            line_text = " ".join(w.text for w in words)
        if words:
            min_x = min(w.x for w in words)
            min_y = min(w.y for w in words)
            max_x = max(w.x + w.width for w in words)
            max_y = max(w.y + w.height for w in words)
            lx, ly, lw, lh = min_x, min_y, max(0, max_x - min_x), max(0, max_y - min_y)
        else:
            lx, ly, lw, lh = 0, 0, 0, 0
        lines.append(OCRLine(text=line_text, x=lx, y=ly, width=lw, height=lh, words=tuple(words)))
        texts.append(line_text)

    combined = "\n".join(texts).strip()
    return OCRLayout(
        lines=tuple(lines),
        text=combined,
        readable=_is_readable(combined),
        origin_x=origin_x,
        origin_y=origin_y,
        dpi_scale=dpi_scale if dpi_scale > 0 else 1.0,
        image_width=image_width,
        image_height=image_height,
    )


def extract_text(image: Image.Image) -> tuple[str, bool]:
    """Return text and a readability heuristic. Windows exposes no confidence score."""
    try:
        text = _windows_ocr(image)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return "", False
    return text, _is_readable(text)


def extract_layout(
    image: Image.Image,
    *,
    origin_x: int = 0,
    origin_y: int = 0,
    dpi_scale: float = 1.0,
    layout_provider: Callable[[Image.Image], dict[str, object]] | None = None,
) -> OCRLayout:
    """Return spatial OCR lines and word bounding boxes respecting monitor origin & DPI."""
    width, height = getattr(image, "size", (0, 0))
    provider = layout_provider or _windows_ocr_layout
    try:
        payload = provider(image)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, subprocess.SubprocessError):
        return OCRLayout(
            lines=(),
            text="",
            readable=False,
            origin_x=origin_x,
            origin_y=origin_y,
            dpi_scale=dpi_scale if dpi_scale > 0 else 1.0,
            image_width=int(width),
            image_height=int(height),
        )
    return _parse_layout_payload(
        payload,
        origin_x=origin_x,
        origin_y=origin_y,
        dpi_scale=dpi_scale,
        image_width=int(width),
        image_height=int(height),
    )


def locate_text(
    layout: OCRLayout,
    query: str,
    *,
    case_sensitive: bool = False,
) -> list[OCRLine]:
    """Localiza linhas OCR que contenham o texto procurado (ex.: 'Exportar', 'Salvar como')."""
    raw_q = " ".join((query or "").strip().split())
    if not raw_q:
        return []
    needle = raw_q if case_sensitive else raw_q.casefold()
    matches: list[OCRLine] = []
    for line in layout.lines:
        haystack = line.text if case_sensitive else line.text.casefold()
        if needle in haystack:
            matches.append(line)
    return matches


__all__ = [
    "OCRBox",
    "OCRLayout",
    "OCRLine",
    "extract_layout",
    "extract_text",
    "locate_text",
]
