"""Bootstrap da aplicação GUI PySide6, System Tray e Atalho Global do Panda."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from panda.__main__ import build_orchestrator
from panda.gui.floating_avatar import FloatingAvatarWidget
from panda.gui.hotkey import GlobalHotkeyManager
from panda.gui.main_window import MainWindow, apply_dark_theme
from panda.gui.theme import create_panda_icon
from panda.gui.tray import PandaTrayIcon

logger = logging.getLogger("panda.app")


def main(data_dir: Path | None = None, *, choose: bool = False) -> int:
    """Inicializa QApplication, orquestrador, bandeja, atalho global e janela principal."""
    existing_app = QApplication.instance()
    if isinstance(existing_app, QApplication):
        app = existing_app
    else:
        app = QApplication(sys.argv)

    app.setApplicationName("Panda")
    app.setQuitOnLastWindowClosed(False)
    apply_dark_theme(app)

    from panda.private_data import select_folder

    data_dir = select_folder(data_dir, gui=True, choose=choose)
    if data_dir is None:
        return 0
    orchestrator, db = build_orchestrator(data_dir=data_dir)
    from panda.services.ui_automation import inspect_active_window

    orchestrator.uia_observer = inspect_active_window
    from panda.services.ollama_launcher import ensure_ollama_running_async

    ensure_ollama_running_async(
        orchestrator.config.ollama_base_url,
        auto_start=orchestrator.config.ollama_auto_start,
    )
    icon = create_panda_icon()
    hotkey_manager = GlobalHotkeyManager(hotkey_id=1)
    mute_hotkey_manager = GlobalHotkeyManager(hotkey_id=2)
    tray = PandaTrayIcon(orchestrator, icon=icon)
    avatar = FloatingAvatarWidget()
    window = MainWindow(
        orchestrator,
        hotkey_manager=hotkey_manager,
        mute_hotkey_manager=mute_hotkey_manager,
        tray_icon=tray,
        floating_avatar=avatar,
        minimize_to_tray=True,
    )

    try:
        hotkey_manager.install_filter(app)
        mute_hotkey_manager.install_filter(app)
        ok, err_msg = hotkey_manager.register(orchestrator.config.global_hotkey)
        mute_ok, mute_err = mute_hotkey_manager.register(orchestrator.config.mute_hotkey)
        if not mute_ok and mute_err:
            logger.warning("Atalho de mutar escuta não registrado: %s", mute_err)
        window.status_view.set_hotkey_status(
            orchestrator.config.global_hotkey,
            ok,
            err_msg,
        )
        if not ok and err_msg:
            logger.warning("Atalho global não registrado na inicialização: %s", err_msg)

        if QSystemTrayIcon.isSystemTrayAvailable():
            tray.show()

        if orchestrator.config.floating_avatar_enabled:
            avatar.show()

        if not (
            orchestrator.config.start_minimized_to_avatar
            and orchestrator.config.floating_avatar_enabled
        ):
            window.show()
        return int(app.exec())
    finally:
        hotkey_manager.unregister()
        hotkey_manager.remove_filter()
        mute_hotkey_manager.unregister()
        mute_hotkey_manager.remove_filter()
        window.force_quit = True
        window.shutdown()
        tray.hide()
        try:
            orchestrator.close()
        finally:
            db.close()


run_gui = main

__all__ = ["main", "run_gui"]
