"""Ícone e menu da bandeja do sistema (System Tray) do Panda."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from panda.core.orchestrator import PandaOrchestrator
from panda.gui.theme import create_panda_icon


class PandaTrayIcon(QSystemTrayIcon):
    """Bandeja do sistema em português brasileiro integrada ao `PandaOrchestrator`."""

    open_requested = Signal()
    listen_requested = Signal()
    silent_toggled = Signal(bool)
    wake_word_toggled = Signal(bool)
    avatar_toggle_requested = Signal()
    free_vram_requested = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        orchestrator: PandaOrchestrator,
        icon: QIcon | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(icon or create_panda_icon(), parent)
        self._orchestrator = orchestrator

        self._menu = QMenu()
        self.action_open = QAction("Abrir Panda", self._menu)
        self.action_listen = QAction("Ouvir Comando", self._menu)
        self.action_wake_word = QAction('Escuta Contínua ("Panda")', self._menu)
        self.action_wake_word.setCheckable(True)
        self.action_avatar = QAction("Mostrar/Ocultar Avatar", self._menu)
        self.action_silent = QAction("Alternar Silencioso", self._menu)
        self.action_silent.setCheckable(True)
        self.action_free_vram = QAction("Liberar VRAM agora", self._menu)
        self.action_quit = QAction("Sair", self._menu)

        self._menu.addAction(self.action_open)
        self._menu.addAction(self.action_listen)
        self._menu.addAction(self.action_wake_word)
        self._menu.addAction(self.action_avatar)
        self._menu.addAction(self.action_silent)
        self._menu.addAction(self.action_free_vram)
        self._menu.addSeparator()
        self._menu.addAction(self.action_quit)

        self.setContextMenu(self._menu)

        self.action_open.triggered.connect(self.open_requested.emit)
        self.action_listen.triggered.connect(self.listen_requested.emit)
        self.action_wake_word.triggered.connect(self.wake_word_toggled.emit)
        self.action_avatar.triggered.connect(self.avatar_toggle_requested.emit)
        self.action_silent.triggered.connect(self._on_toggle_silent)
        self.action_free_vram.triggered.connect(self.free_vram_requested.emit)
        self.action_quit.triggered.connect(self.quit_requested.emit)
        self.activated.connect(self._on_activated)

        self.sync_silent_state(self._orchestrator.silent_mode)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.open_requested.emit()

    def _on_toggle_silent(self) -> None:
        new_state = self._orchestrator.toggle_silent_mode()
        self.sync_silent_state(new_state)
        self.silent_toggled.emit(new_state)

    def sync_silent_state(self, silent: bool) -> None:
        """Sincroniza o estado visual do modo silencioso no menu e tooltip."""
        self.action_silent.blockSignals(True)
        self.action_silent.setChecked(bool(silent))
        if silent:
            self.action_silent.setText("Alternar Silencioso (Ativo)")
            self.setToolTip("Panda — Assistente de Voz (Modo Silencioso)")
        else:
            self.action_silent.setText("Alternar Silencioso")
            self.setToolTip("Panda — Assistente de Voz")
        self.action_silent.blockSignals(False)

    def sync_wake_word_state(self, enabled: bool) -> None:
        self.action_wake_word.blockSignals(True)
        self.action_wake_word.setChecked(bool(enabled))
        self.action_wake_word.setText(
            'Escuta Contínua ("Panda") — Ativa'
            if enabled
            else 'Escuta Contínua ("Panda")'
        )
        self.action_wake_word.blockSignals(False)

    def notify(self, title: str, message: str, duration_ms: int = 3500) -> None:
        """Exibe notificação na bandeja quando o sistema suportar."""
        if QSystemTrayIcon.isSystemTrayAvailable() and self.isVisible():
            self.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, duration_ms)


__all__ = ["PandaTrayIcon"]
