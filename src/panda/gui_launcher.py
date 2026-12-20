"""Ponto de entrada dedicado para o executável GUI do Panda (sem janela de console)."""

from __future__ import annotations

import os
import sys


def _ensure_stdio() -> None:
    """Garante stdout/stderr válidos em builds PyInstaller `--windowed`."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> int:
    _ensure_stdio()
    if sys.argv[1:] == ["--vision-self-test"]:
        # Exercise the packaged GUI and OCR without opening a vault or the desktop.
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        import win32clipboard
        import win32ui
        from PIL import Image, ImageDraw, ImageFont
        from PySide6.QtWidgets import QApplication
        from panda.gui.views.status_view import StatusView
        from panda.gui.vision import VisionCapture
        from panda.vision import VisionSession
        from panda.vision_ocr import extract_text

        app = QApplication([])
        view = StatusView()
        capture = VisionCapture(view)
        session = VisionSession()
        from panda.audio.wake_word import normalize_phrase
        actions = view.vision_button.menu().actions()
        if not actions or not all(session.route(normalize_phrase(a.text()), False) for a in actions):
            return 2
        with Image.new("RGB", (500, 130), "white") as frame:
            ImageDraw.Draw(frame).text((20, 20), "PANDA 7524", font=ImageFont.truetype(
                os.path.join(os.environ["SystemRoot"], "Fonts", "arial.ttf"), 48), fill="black")
            text, readable = extract_text(frame)
        capture.shutdown()
        view.close()
        app.quit()
        return 0 if readable and "7524" in text else 3
    from panda.app import main as gui_main

    return gui_main(choose="--choose-data-dir" in sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
