"""Exercise OCR using only a synthetic in-memory Portuguese screenshot."""

import argparse
import os
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from panda.vision_ocr import extract_text

LINES = ("Configurações do Panda", "Selecione uma opção", "Salvar alterações")


def sample() -> Image.Image:
    image = Image.new("RGB", (640, 200), "#13171f")
    draw = ImageDraw.Draw(image)
    font_file = Path(os.getenv("SystemRoot", "C:/Windows")) / "Fonts/segoeui.ttf"
    font = ImageFont.truetype(str(font_file) if font_file.exists() else "DejaVuSans.ttf", 32)
    for row, line in enumerate(LINES):
        draw.text((20, 10 + row * 60), line, fill="white", font=font)
    return image


def benchmark():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rapid", action="store_true", help="Also test build/ocrbench")
    args = parser.parse_args()
    image = sample()
    for engine in (["Windows", "RapidOCR"] if args.rapid else ["Windows"]):
        for iteration in range(3):
            start = time.perf_counter()
            if engine == "Windows":
                text, _ = extract_text(image)
            else:
                if iteration == 0:
                    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build/ocrbench"))
                    from rapidocr_onnxruntime import RapidOCR
                    rapid = RapidOCR()
                rows, _ = rapid(image)
                text = "\n".join(row[1] for row in rows or [])
            elapsed = time.perf_counter() - start
            matches = sum(line in text.splitlines() for line in LINES)
            print(f"{engine}: {elapsed * 1000:.0f} ms; exact lines {matches}/{len(LINES)}")
            print(text)


if __name__ == "__main__":
    benchmark()
