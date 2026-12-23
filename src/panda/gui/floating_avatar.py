"""Widget flutuante do avatar Panda no canto da tela com balões de diálogo."""

from __future__ import annotations

import ctypes
import sys
import time
import weakref
from math import sin

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, Qt, QTimer, Signal
from PySide6.QtGui import QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from panda.core.orchestrator import AssistantState, PipelineResult
from panda.gui.avatar_art import draw_avatar
from panda.gui.speech_bubble import SpeechBubblePopup, work_area

_HWND_TOPMOST = -1
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010


def _enforce_topmost(widget: QWidget | None) -> bool:
    """Reforça HWND_TOPMOST no Windows sem roubar foco (seguro em offscreen/testes)."""
    if widget is None or sys.platform != "win32":
        return False
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        ctypes.windll.user32.SetWindowPos(
            hwnd,
            _HWND_TOPMOST,
            0,
            0,
            0,
            0,
            _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE,
        )
        return True
    except Exception:
        return False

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


def _format_countdown(seconds: int) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


class _CountdownBadgePopup(QWidget):
    """Pílula flutuante compacta (click-through) com contagem de Modo Foco e/ou timer."""

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._focus_seconds: int | None = None
        self._timer_seconds: int | None = None
        self._items: list[tuple[str, str]] = []

    def update_values(self, focus_seconds: int | None, timer_seconds: int | None) -> bool:
        self._focus_seconds = None if focus_seconds is None else max(0, int(focus_seconds))
        self._timer_seconds = None if timer_seconds is None else max(0, int(timer_seconds))
        items: list[tuple[str, str]] = []
        if self._focus_seconds is not None:
            items.append((f"Foco {_format_countdown(self._focus_seconds)}", "#ff5c6c"))
        if self._timer_seconds is not None:
            items.append((_format_countdown(self._timer_seconds), "#70f4b1"))
        self._items = items
        if not items:
            self.hide()
            return False
        from PySide6.QtGui import QFont

        font = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
        self.setFont(font)
        fm = self.fontMetrics()
        pill_h = 20
        gap = 4
        max_w = max(fm.horizontalAdvance(text) + 22 for text, _ in items)
        total_h = len(items) * pill_h + (len(items) - 1) * gap
        self.resize(max_w + 4, total_h + 4)
        self.update()
        return True

    def position_near(self, anchor: QWidget) -> None:
        if not self._items:
            return
        area = work_area(anchor)
        x = anchor.x() + (anchor.width() - self.width()) // 2
        y = anchor.y() - self.height() - 2
        if y < area.top():
            y = anchor.y() + anchor.height() + 2
        x = max(area.left(), min(x, area.right() - self.width() + 1))
        y = max(area.top(), min(y, area.bottom() - self.height() + 1))
        self.move(x, y)

    def paintEvent(self, _event: object) -> None:
        if not self._items:
            return
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QBrush, QColor, QFont, QPen

        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            y = 2.0
            pill_h = 20.0
            pill_w = float(self.width() - 4)
            for text, hex_color in self._items:
                qc = QColor(hex_color)
                rect = QRectF(2.0, y, pill_w, pill_h)
                painter.setBrush(QBrush(QColor(12, 17, 17, 232)))
                painter.setPen(QPen(QColor(qc.red(), qc.green(), qc.blue(), 190), 1.0))
                painter.drawRoundedRect(rect, pill_h / 2.0, pill_h / 2.0)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(qc)
                painter.drawEllipse(QRectF(9.0, y + 7.0, 6.0, 6.0))
                painter.setPen(qc)
                text_rect = QRectF(17.0, y, pill_w - 22.0, pill_h)
                painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
                y += pill_h + 4.0


class FloatingAvatarWidget(QWidget):
    """Avatar flutuante do Panda no canto da tela com suporte a arraste, menu e balões."""

    listen_requested = Signal()
    conversation_requested = Signal()
    interrupt_requested = Signal()
    emergency_stop_requested = Signal()
    stop_focus_requested = Signal()
    free_vram_requested = Signal()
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
        self._emotion: str = "neutral"
        self._silent_mode: bool = False
        self._bubbles_enabled: bool = True
        self._countdown_enabled: bool = True
        self._floating_enabled: bool = True
        self._contextual_animations: bool = True
        self._motion_paused_until: float = 0.0
        self._vision_origin: QPoint | None = None
        self._move_anim: QPropertyAnimation | None = None
        self._countdown_duration: float = 0.0
        self._countdown_deadline: float = 0.0
        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(2500)
        self._topmost_timer.timeout.connect(self._ensure_topmost)
        self._positioned: bool = False
        self._drag_start_global: QPoint | None = None
        self._drag_origin_pos: QPoint | None = None
        self._dragged: bool = False

        self.bubble = SpeechBubblePopup()
        self.bubble.confirmation_responded.connect(self.confirmation_responded.emit)
        self.countdown_badge = _CountdownBadgePopup()

        self._menu = QMenu(self)
        self._action_listen = self._menu.addAction("Ouvir Comando")
        self._conversation_active = False
        self._focus_remaining_minutes: int | None = None
        self._action_conversation = self._menu.addAction("Iniciar conversa")
        self._action_conversation.triggered.connect(self.conversation_requested.emit)
        self._action_interrupt = self._menu.addAction("Interromper fala")
        self._action_interrupt.triggered.connect(self.interrupt_requested.emit)
        self._action_emergency = self._menu.addAction("Parar tarefa (emergência)")
        self._action_emergency.triggered.connect(self.emergency_stop_requested.emit)
        self._action_stop_focus = self._menu.addAction("Encerrar Modo Foco")
        self._action_stop_focus.triggered.connect(self.stop_focus_requested.emit)
        self._action_stop_focus.setVisible(False)
        self._action_wake_word = self._menu.addAction('Escuta Contínua ("Panda")')
        self._action_wake_word.setCheckable(True)
        self._action_open = self._menu.addAction("Abrir Painel Completo")
        self._action_pause_motion = self._menu.addAction("Ficar parada (1h)")
        self._action_pause_motion.triggered.connect(self._toggle_motion_pause)
        self._action_free_vram = self._menu.addAction("Liberar VRAM agora")
        self._action_free_vram.triggered.connect(self.free_vram_requested.emit)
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

    def set_floating_enabled(self, enabled: bool) -> None:
        self._floating_enabled = bool(enabled)
        self.update()

    def set_contextual_animations_enabled(self, enabled: bool) -> None:
        self._contextual_animations = bool(enabled)

    def is_motion_paused(self) -> bool:
        if self._motion_paused_until <= 0.0:
            return False
        if time.monotonic() >= self._motion_paused_until:
            self._motion_paused_until = 0.0
            self._action_pause_motion.setText("Ficar parada (1h)")
            return False
        return True

    def pause_motion(self, minutes: int = 60) -> None:
        mins = max(1, min(int(minutes), 480))
        self._motion_paused_until = time.monotonic() + (mins * 60.0)
        self._action_pause_motion.setText("Voltar a se mexer")
        self.update()

    def resume_motion(self) -> None:
        self._motion_paused_until = 0.0
        self._action_pause_motion.setText("Ficar parada (1h)")
        self.update()

    def _toggle_motion_pause(self) -> None:
        if self.is_motion_paused():
            self.resume_motion()
        else:
            self.pause_motion(60)

    def _ensure_topmost(self) -> None:
        if self.isVisible():
            _enforce_topmost(self)
        if self.bubble.isVisible():
            _enforce_topmost(self.bubble)

    def _animate_to(self, target: QPoint, duration_ms: int = 300) -> None:
        if self._move_anim is not None:
            self._move_anim.stop()
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(max(80, int(duration_ms)))
        anim.setStartValue(self.pos())
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._move_anim = anim
        anim.start()

    def move_to_position(self, position: str = "opposite") -> None:
        pos_key = (position or "opposite").strip().casefold()
        screens = QApplication.screens()
        current_screen = self.screen() or QApplication.primaryScreen()
        if current_screen is None:
            return
        if pos_key == "other_monitor" and len(screens) > 1:
            target_screen = next((s for s in screens if s is not current_screen), current_screen)
        else:
            target_screen = current_screen
        area = target_screen.availableGeometry()
        pad = 22
        left_x = area.left() + pad
        right_x = max(left_x, area.right() - self.width() - pad)
        top_y = area.top() + pad
        bot_y = max(top_y, area.bottom() - self.height() - pad)

        if pos_key == "opposite":
            mid_x = area.left() + area.width() // 2
            dest_x = left_x if (self.x() + self.width() // 2) > mid_x else right_x
            dest_y = max(top_y, min(self.y(), bot_y))
        elif pos_key == "top_left":
            dest_x, dest_y = left_x, top_y
        elif pos_key == "top_right":
            dest_x, dest_y = right_x, top_y
        elif pos_key == "bottom_left":
            dest_x, dest_y = left_x, bot_y
        elif pos_key == "other_monitor":
            dest_x, dest_y = right_x, bot_y
        else:
            dest_x, dest_y = right_x, bot_y

        self._positioned = True
        self._animate_to(QPoint(dest_x, dest_y), 300)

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
        prev_state = self._state
        state = AssistantState(state)
        self._state = state
        if state != AssistantState.AWAITING_FOLLOWUP:
            self._countdown_duration = 0.0
            self._countdown_deadline = 0.0
        if state in (AssistantState.AWAITING_CONFIRMATION, AssistantState.AWAITING_CLARIFICATION):
            self._emotion = "neutral"
        if self.isVisible():
            self._clock.start(100 if state == AssistantState.IDLE else 40)
            _enforce_topmost(self)
        # Varredura horizontal suave opcional durante Visão
        if self._contextual_animations and not self.is_motion_paused() and self.isVisible():
            if state == AssistantState.VISION and prev_state != AssistantState.VISION:
                self._vision_origin = self.pos()
                area = work_area(self)
                glide_x = self.x() - 48 if (self.x() - area.left()) > 60 else self.x() + 48
                self._animate_to(QPoint(max(area.left(), min(glide_x, area.right() - self.width())), self.y()), 280)
            elif prev_state == AssistantState.VISION and state != AssistantState.VISION and self._vision_origin is not None:
                origin = self._vision_origin
                self._vision_origin = None
                self._animate_to(origin, 260)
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
        _enforce_topmost(self.bubble)
        _enforce_topmost(self)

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
        if result.status in {"error", "ai_error", "execution_error"} or token:
            self._emotion = "neutral"
        else:
            self._emotion = str(getattr(result, "emotion", "neutral") or "neutral")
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
        self._topmost_timer.start()
        if not self._positioned:
            self.position_bottom_right()
        super().showEvent(event)  # type: ignore[arg-type]
        _enforce_topmost(self)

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
        if self.countdown_badge.isVisible():
            self.countdown_badge.position_near(self)

    def hideEvent(self, event):
        self._clock.stop()
        self._topmost_timer.stop()
        self.bubble.hide()
        self.countdown_badge.hide()
        super().hideEvent(event)

    def moveEvent(self, event):
        super().moveEvent(event)
        if self.bubble.isVisible():
            self.bubble._position_near(self)
        if self.countdown_badge.isVisible():
            self.countdown_badge.position_near(self)

    def hide_with_bubble(self) -> None:
        self.bubble.hide()
        self.countdown_badge.hide()
        self.hide()

    def closeEvent(self, event: object) -> None:
        self.bubble.close()
        self.countdown_badge.close()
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

    def set_focus_badge(self, remaining_minutes: int | None) -> None:
        """Ativa borda e bolinha vermelhas no avatar enquanto o Modo Foco estiver ativo."""
        value = None if remaining_minutes is None else max(0, int(remaining_minutes))
        if value != self._focus_remaining_minutes:
            self._focus_remaining_minutes = value
            self.setToolTip(
                f"Panda — Modo Foco ({value} min restantes)" if value is not None else "Panda"
            )
            if hasattr(self, "_action_stop_focus"):
                self._action_stop_focus.setVisible(value is not None)
            self.update()

    def set_countdowns(self, focus_seconds: int | None, timer_seconds: int | None) -> None:
        """Atualiza a pequena badge flutuante de contagem (Modo Foco e/ou timer)."""
        has_any = self.countdown_badge.update_values(focus_seconds, timer_seconds)
        if has_any and self.isVisible():
            self.countdown_badge.position_near(self)
            if not self.countdown_badge.isVisible():
                self.countdown_badge.show()
            _enforce_topmost(self.countdown_badge)
        else:
            self.countdown_badge.hide()

    def set_audio_source(self, orchestrator):
        self._audio_source = weakref.ref(orchestrator)

    def paintEvent(self, event: object) -> None:
        source = self._audio_source() if self._audio_source else None
        level = getattr(source.audio_capture, "input_level", 0.0) if source and self._state == AssistantState.LISTENING else 0
        if not isinstance(level, (float, int)):
            level = 0
        countdown = self.countdown_fraction() if self._state == AssistantState.AWAITING_FOLLOWUP else None
        t = time.monotonic() - self._start
        float_dy = (
            2.5 * sin(t * 1.4)
            if self._floating_enabled and not self.is_motion_paused()
            else 0.0
        )
        with QPainter(self) as painter:
            draw_avatar(
                painter,
                self._state,
                t,
                level,
                self._conversation_active,
                countdown=countdown,
                emotion=self._emotion,
                float_dy=float_dy,
                focus_mode=self._focus_remaining_minutes is not None,
            )


__all__ = ["FloatingAvatarWidget", "SpeechBubblePopup"]
