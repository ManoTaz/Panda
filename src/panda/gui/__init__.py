"""Camada de interface gráfica PySide6, bandeja do sistema e atalho global do Panda."""

from panda.gui.hotkey import (
    GlobalHotkeyFilter,
    GlobalHotkeyManager,
    WM_HOTKEY,
    parse_hotkey,
)
from panda.gui.main_window import MainWindow, apply_dark_theme
from panda.gui.theme import build_app_stylesheet, create_panda_icon
from panda.gui.tray import PandaTrayIcon
from panda.gui.worker import PipelineWorker

__all__ = [
    "GlobalHotkeyFilter",
    "GlobalHotkeyManager",
    "MainWindow",
    "PandaTrayIcon",
    "PipelineWorker",
    "WM_HOTKEY",
    "apply_dark_theme",
    "build_app_stylesheet",
    "create_panda_icon",
    "parse_hotkey",
]
