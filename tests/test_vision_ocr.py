"""Unit tests for the offline Windows OCR boundary."""

import subprocess

import pytest
from PIL import Image

from panda import vision_ocr


@pytest.mark.parametrize("text, reliable", [
    ("", False), ("...!", False), ("a", False), ("Erro \ufffd", False),
    ("Configurações do Panda\nSalvar alterações", True),
])
def test_readability(monkeypatch, text, reliable):
    monkeypatch.setattr(vision_ocr, "_windows_ocr", lambda image: text)
    assert vision_ocr.extract_text(Image.new("RGB", (8, 8))) == (text, reliable)


@pytest.mark.parametrize("error", [
    FileNotFoundError(), subprocess.TimeoutExpired("ocr", 12),
    subprocess.CalledProcessError(1, "ocr"),
])
def test_unavailable(monkeypatch, error):
    def fail(image):
        raise error

    monkeypatch.setattr(vision_ocr, "_windows_ocr", fail)
    assert vision_ocr.extract_text(Image.new("RGB", (8, 8))) == ("", False)


@pytest.mark.skipif(vision_ocr.os.name != "nt", reason="Windows only")
def test_png_pipe(monkeypatch):
    def fake_run(command, **options):
        assert options["input"].startswith(b"\x89PNG")
        assert options["creationflags"] == subprocess.CREATE_NO_WINDOW
        assert options["timeout"] > 0
        return subprocess.CompletedProcess(command, 0, "Opções\r\nSalvar\r\n".encode())

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert vision_ocr.extract_text(Image.new("RGBA", (8, 8))) == ("Opções\nSalvar", True)
