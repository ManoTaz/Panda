"""Widget flutuante do avatar Panda no canto da tela com balões de diálogo."""

from __future__ import annotations

import time
import weakref

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from panda.core.orchestrator import AssistantState, PipelineResult
from panda.gui.avatar_art import draw_avatar
from panda.gui.speech_bubble import SpeechBubblePopup, work_area

_STATE_TOOLTIPS: dict[AssistantState, str] = {
    AssistantState.IDLE: "Panda — Clique para falar",
    AssistantState.LISTENING: "Panda — Ouvindo...",
    AssistantState.TRANSCRIBING: "Panda — Transcrevendo...",
    AssistantState.INTERPRETING: "Panda — Pensando...",
    AssistantState.EXECUTING: "Panda — Executando...",
    AssistantState.AWAITING_FOLLOWUP: "Panda — Aguardando complemento...",
    AssistantState.AWAITING_CONFIRMATION: "Panda — Aguardando confirmação",
    AssistantState.AWAITING_CLARIFICATION: "Panda — Aguardando esclarecimento",
    AssistantState.RESPONDING: "Panda — Respondendo...",
    AssistantState.VISION: "Panda — Analisando imagem...",
    AssistantState.RESEARCH: "Panda — Pesquisando na internet...",
}


class FloatingAvatarWidget(QWidget):
    """Avatar flutuante do Panda no canto da tela com suporte a arraste, menu e balões."""

    listen_requested = Signal()
    conversation_requested = Signal()
    interrupt_requested = Signal()
    emergency_stop_requested = Signal()
    open_panel_requested = Signal()
    silent_toggled = Signal(bool)
    wake_word_toggled = Signal(bool)
    confirmation_responded = Signal(str, bool)
    quit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(88, 88)
        self._start = time.monotonic()
        self._clock = QTimer(self)
        self._clock.timeout.connect(self.update)
        self._audio_source = None
        self._screen = None
        self._screen_connected = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._state: AssistantState = AssistantState.IDLE
        self._silent_mode: bool = False
        self._bubbles_enabled: bool = True
        self._countdown_enabled: bool = True
        self._countdown_duration: float = 0.0
        self._countdown_deadline: float = 0.0
        self._positioned: bool = False
        self._drag_start_global: QPoint | None = None
        self._drag_origin_pos: QPoint | None = None
        self._dragged: bool = False

        self.bubble = SpeechBubblePopup()
        self.bubble.confirmation_responded.connect(self.confirmation_responded.emit)

        self._menu = QMenu(self)
        self._action_listen = self._menu.addAction("Ouvir Comando")
        self._conversation_active = False
        self._action_conversation = self._menu.addAction("Iniciar conversa")
        self._action_conversation.triggered.connect(self.conversation_requested.emit)
        self._action_interrupt = self._menu.addAction("Interromper fala")
        self._action_interrupt.triggered.connect(self.interrupt_requested.emit)
        self._action_emergency = self._menu.addAction("Parar tarefa (emergência)")
        self._action_emergency.triggered.connect(self.emergency_stop_requested.emit)
        self._action_wake_word = self._menu.addAction('Escuta Contínua ("Panda")')
        self._action_wake_word.setCheckable(True)
        self._action_open = self._menu.addAction("Abrir Painel Completo")
        self._action_silent = self._menu.addAction("Modo Silencioso (só balões)")
        self._action_silent.setCheckable(True)
        self._menu.addSeparator()
        self._action_hide = self._menu.addAction("Ocultar Avatar")
        self._action_quit = self._menu.addAction("Sair do Panda")

        self._action_listen.triggered.connect(self.listen_requested.emit)
        self._action_wake_word.triggered.connect(self._on_toggle_wake_word)
        self._action_open.triggered.connect(self.open_panel_requested.emit)
        self._action_silent.triggered.connect(self._on_toggle_silent)
        self._action_hide.triggered.connect(self.hide_with_bubble)
        self._action_quit.triggered.connect(self.quit_requested.emit)

        self.set_state(AssistantState.IDLE)

    def _on_toggle_silent(self) -> None:
        self._silent_mode = self._action_silent.isChecked()
        self.silent_toggled.emit(self._silent_mode)

    def _on_toggle_wake_word(self) -> None:
        self.wake_word_toggled.emit(self._action_wake_word.isChecked())

    def set_wake_word_enabled(self, enabled: bool) -> None:
        self._action_wake_word.blockSignals(True)
        self._action_wake_word.setChecked(bool(enabled))
        self._action_wake_word.blockSignals(False)

    def set_silent_mode(self, enabled: bool) -> None:
        self._silent_mode = bool(enabled)
        self._action_silent.blockSignals(True)
        self._action_silent.setChecked(self._silent_mode)
        self._action_silent.blockSignals(False)

    def set_bubbles_enabled(self, enabled: bool) -> None:
        self._bubbles_enabled = bool(enabled)
        if not self._bubbles_enabled:
            self.bubble.hide()

    def set_countdown_enabled(self, enabled: bool) -> None:
        self._countdown_enabled = bool(enabled)
        if not self._countdown_enabled:
            self.stop_countdown()

    def start_countdown(self, duration_s: float) -> None:
        dur = max(0.1, float(duration_s))
        self._countdown_duration = dur
        self._countdown_deadline = time.monotonic() + dur
        if self.isVisible():
            self._clock.start(40)
        self.update()

    def stop_countdown(self) -> None:
        self._countdown_duration = 0.0
        self._countdown_deadline = 0.0
        self.update()

    def countdown_fraction(self) -> float | None:
        if not self._countdown_enabled or self._countdown_duration <= 0.0:
            return None
        remaining = max(0.0, self._countdown_deadline - time.monotonic())
        return min(1.0, remaining / self._countdown_duration)

    def set_conversation_active(self, active: bool) -> None:
        self._conversation_active = active
        self._action_conversation.setText("Encerrar conversa" if active else "Iniciar conversa")
        self._action_listen.setEnabled(not active)
        self._update_tooltip()
        self.update()

    def _update_tooltip(self) -> None:
        prefix = "Conversa ativa · " if self._conversation_active else ""
        self.setToolTip(prefix + _STATE_TOOLTIPS.get(self._state, "Panda"))

    def set_state(self, state: AssistantState) -> None:
        state = AssistantState(state)
        self._state = state
        if state != AssistantState.AWAITING_FOLLOWUP:
            self._countdown_duration = 0.0
            self._countdown_deadline = 0.0
        if self.isVisible():
            self._clock.start(100 if state == AssistantState.IDLE else 40)
        self._action_interrupt.setEnabled(state == AssistantState.RESPONDING)
        self._update_tooltip()
        self.update()
        if self.bubble._writing and state in (AssistantState.INTERPRETING, AssistantState.RESEARCH):
            return
        if state in (AssistantState.INTERPRETING, AssistantState.EXECUTING,
                     AssistantState.VISION, AssistantState.RESEARCH):
            self.bubble.hide()

    def show_bubble(
        self,
        text: str,
        *,
        title: str = "Panda",
        confirmation_token: str | None = None,
        timeout_ms: int = 7000,
    ) -> None:
        if not self._bubbles_enabled or not self.isVisible():
            return
        self.bubble.show_message(
            text,
            anchor_widget=self,
            title=title,
            confirmation_token=confirmation_token,
            timeout_ms=timeout_ms,
        )

    def preview_writing(self, text: str, first: bool) -> None:
        if not self._bubbles_enabled or not self.isVisible():
            return
        if first:
            self.bubble.show_message(text, anchor_widget=self, title="Escrevendo…",
                                     timeout_ms=0, writing=True)
        elif self.bubble.isVisible():
            self.bubble.message_label.setPlainText(text)
            self.bubble._position_near(self)
        scroll = self.bubble.message_label.verticalScrollBar()
        scroll.setValue(scroll.maximum())

    def apply_result(self, result: PipelineResult) -> None:
        if not self._bubbles_enabled or not self.isVisible():
            return
        token = (
            result.confirmation_token
            if result.state == AssistantState.AWAITING_CONFIRMATION
            else None
        )
        title = "Confirmação" if token else "Panda"
        if token and "Capturar todos" in result.message:
            title = "Confirmar captura"
        elif result.state == AssistantState.AWAITING_CLARIFICATION:
            title = "Uma dúvida"
        if result.status == "error":
            title = "Panda — Aviso"
        if token and result.confirmation_label == "Inserir":
            title = "Revisar texto"
        self.bubble.confirm_button.setText(result.confirmation_label)
        self.show_bubble(
            result.message,
            title=title,
            confirmation_token=token,
            timeout_ms=8000,
        )

    def position_bottom_right(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        x = avail.right() - self.width() - 22
        y = avail.bottom() - self.height() - 22
        self.move(max(avail.left() + 8, x), max(avail.top() + 8, y))
        self._positioned = True

    def showEvent(self, event: object) -> None:
        if not self._screen_connected and self.windowHandle():
            self.windowHandle().screenChanged.connect(self._watch_screen)
            self._screen_connected = True
        self._watch_screen(self.screen())
        self._clock.start(100 if self._state == AssistantState.IDLE else 40)
        if not self._positioned:
            self.position_bottom_right()
        super().showEvent(event)  # type: ignore[arg-type]

    def _watch_screen(self, screen):
        if self._screen is screen:
            return
        if self._screen is not None:
            try:
                self._screen.availableGeometryChanged.disconnect(self._fit)
                self._screen.logicalDotsPerInchChanged.disconnect(self._fit)
            except RuntimeError:
                pass
        self._screen = screen
        if screen:
            screen.availableGeometryChanged.connect(self._fit)
            screen.logicalDotsPerInchChanged.connect(self._fit)
            QTimer.singleShot(0, self, self._fit)

    def _fit(self):
        if not self.isVisible():
            return
        area = work_area(self)
        self.move(max(area.left(), min(self.x(), area.right()-self.width()+1)),
                  max(area.top(), min(self.y(), area.bottom()-self.height()+1)))
        if self.bubble.isVisible():
            self.bubble._position_near(self)

    def hideEvent(self, event):
        self._clock.stop()
        self.bubble.hide()
        super().hideEvent(event)

    def moveEvent(self, event):
        super().moveEvent(event)
        if self.bubble.isVisible():
            self.bubble._position_near(self)

    def hide_with_bubble(self) -> None:
        self.bubble.hide()
        self.hide()

    def closeEvent(self, event: object) -> None:
        self.bubble.close()
        super().closeEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_global = event.globalPosition().toPoint()
            self._drag_origin_pos = self.pos()
            self._dragged = False
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._menu.exec(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            event.buttons() & Qt.MouseButton.LeftButton
            and self._drag_start_global is not None
            and self._drag_origin_pos is not None
        ):
            delta = event.globalPosition().toPoint() - self._drag_start_global
            if delta.manhattanLength() > 5:
                self._dragged = True
                pos = self._drag_origin_pos + delta
                screen = QApplication.screenAt(event.globalPosition().toPoint()) or self.screen()
                area = screen.availableGeometry().adjusted(10, 10, -10, -10)
                self.move(max(area.left(), min(pos.x(), area.right()-self.width()+1)),
                          max(area.top(), min(pos.y(), area.bottom()-self.height()+1)))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            was_dragged = self._dragged
            self._drag_start_global = None
            self._drag_origin_pos = None
            self._dragged = False
            if not was_dragged:
                self.listen_requested.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_panel_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def set_audio_source(self, orchestrator):
        self._audio_source = weakref.ref(orchestrator)

    def paintEvent(self, event: object) -> None:
        source = self._audio_source() if self._audio_source else None
        level = getattr(source.audio_capture, "input_level", 0.0) if source and self._state == AssistantState.LISTENING else 0
        if not isinstance(level, (float, int)):
            level = 0
        countdown = self.countdown_fraction() if self._state == AssistantState.AWAITING_FOLLOWUP else None
        with QPainter(self) as painter:
            draw_avatar(
                painter,
                self._state,
                time.monotonic() - self._start,
                level,
                self._conversation_active,
                countdown=countdown,
            )


__all__ = ["FloatingAvatarWidget", "SpeechBubblePopup"]
