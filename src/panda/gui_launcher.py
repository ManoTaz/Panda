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
    from panda.app import main as gui_main

    return gui_main(choose="--choose-data-dir" in sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
