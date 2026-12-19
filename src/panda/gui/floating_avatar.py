"""Widget flutuante do avatar Panda no canto da tela com balões de diálogo."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from panda.core.orchestrator import AssistantState, PipelineResult

_STATE_RING_COLORS: dict[AssistantState, str] = {
    AssistantState.IDLE: "#10b981",
    AssistantState.LISTENING: "#22c55e",
    AssistantState.TRANSCRIBING: "#38bdf8",
    AssistantState.INTERPRETING: "#f59e0b",
    AssistantState.EXECUTING: "#a855f7",
    AssistantState.AWAITING_CONFIRMATION: "#f59e0b",
    AssistantState.AWAITING_CLARIFICATION: "#f59e0b",
    AssistantState.RESPONDING: "#38bdf8",
}

_STATE_TOOLTIPS: dict[AssistantState, str] = {
    AssistantState.IDLE: "Panda — Clique para falar",
    AssistantState.LISTENING: "Panda — Ouvindo...",
    AssistantState.TRANSCRIBING: "Panda — Transcrevendo...",
    AssistantState.INTERPRETING: "Panda — Pensando...",
    AssistantState.EXECUTING: "Panda — Executando...",
    AssistantState.AWAITING_CONFIRMATION: "Panda — Aguardando confirmação",
    AssistantState.AWAITING_CLARIFICATION: "Panda — Aguardando esclarecimento",
    AssistantState.RESPONDING: "Panda — Respondendo...",
}


class SpeechBubblePopup(QWidget):
    """Balão de diálogo flutuante exibido próximo ao avatar do Panda."""

    confirmation_responded = Signal(str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._pending_token: str | None = None
        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self.hide)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        self.card = QFrame()
        self.card.setObjectName("PandaBubbleCard")
        self.card.setStyleSheet(
            """
            #PandaBubbleCard {
                background-color: #161b26;
                border: 1.5px solid #10b981;
                border-radius: 14px;
            }
            QLabel {
                color: #f1f5f9;
                font-size: 13px;
                background: transparent;
            }
            QPushButton#BubbleClose {
                background: transparent;
                color: #94a3b8;
                border: none;
                font-size: 14px;
                font-weight: 700;
                padding: 0 4px;
            }
            QPushButton#BubbleClose:hover {
                color: #f8fafc;
            }
            QPushButton#BubbleConfirm {
                background-color: #10b981;
                color: #052e16;
                border: none;
                border-radius: 8px;
                padding: 5px 12px;
                font-weight: 700;
                font-size: 12px;
            }
            QPushButton#BubbleConfirm:hover {
                background-color: #34d399;
            }
            QPushButton#BubbleCancel {
                background-color: #334155;
                color: #f1f5f9;
                border: none;
                border-radius: 8px;
                padding: 5px 12px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton#BubbleCancel:hover {
                background-color: #475569;
            }
            """
        )

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 10, 12, 12)
        card_layout.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.title_label = QLabel("Panda")
        self.title_label.setStyleSheet("color: #34d399; font-weight: 700; font-size: 12px;")
        top_row.addWidget(self.title_label)
        top_row.addStretch(1)

        self.close_button = QPushButton("×")
        self.close_button.setObjectName("BubbleClose")
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.clicked.connect(self.hide)
        top_row.addWidget(self.close_button)
        card_layout.addLayout(top_row)

        self.message_label = QLabel("")
        self.message_label.setWordWrap(True)
        self.message_label.setMaximumWidth(310)
        card_layout.addWidget(self.message_label)

        self.actions_row = QHBoxLayout()
        self.actions_row.setSpacing(8)
        self.confirm_button = QPushButton("Confirmar")
        self.confirm_button.setObjectName("BubbleConfirm")
        self.confirm_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_button.clicked.connect(lambda: self._respond(True))

        self.cancel_button = QPushButton("Cancelar")
        self.cancel_button.setObjectName("BubbleCancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(lambda: self._respond(False))

        self.actions_row.addWidget(self.confirm_button)
        self.actions_row.addWidget(self.cancel_button)
        self.actions_row.addStretch(1)
        card_layout.addLayout(self.actions_row)

        self.confirm_button.hide()
        self.cancel_button.hide()

        outer.addWidget(self.card)

    def _respond(self, approved: bool) -> None:
        token = self._pending_token
        self._pending_token = None
        self.confirm_button.hide()
        self.cancel_button.hide()
        self.hide()
        if token:
            self.confirmation_responded.emit(token, approved)

    def show_message(
        self,
        text: str,
        *,
        anchor_widget: QWidget,
        title: str = "Panda",
        confirmation_token: str | None = None,
        timeout_ms: int = 7000,
    ) -> None:
        """Exibe o balão ancorado acima/à esquerda do avatar."""
        self._auto_hide_timer.stop()
        self._pending_token = confirmation_token
        self.title_label.setText(title)
        self.message_label.setText(text)

        is_confirm = bool(confirmation_token)
        self.confirm_button.setVisible(is_confirm)
        self.cancel_button.setVisible(is_confirm)

        self.adjustSize()
        self._position_near(anchor_widget)
        self.show()
        self.raise_()

        if not is_confirm and timeout_ms > 0:
            self._auto_hide_timer.start(timeout_ms)

    def _position_near(self, anchor: QWidget) -> None:
        screen = anchor.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        anchor_geo = anchor.frameGeometry()
        bubble_size = self.sizeHint()

        x = anchor_geo.right() - bubble_size.width()
        y = anchor_geo.top() - bubble_size.height() - 6

        if x < avail.left() + 8:
            x = avail.left() + 8
        if x + bubble_size.width() > avail.right() - 8:
            x = avail.right() - bubble_size.width() - 8
        if y < avail.top() + 8:
            y = anchor_geo.bottom() + 6

        self.move(x, y)


class FloatingAvatarWidget(QWidget):
    """Avatar flutuante do Panda no canto da tela com suporte a arraste, menu e balões."""

    listen_requested = Signal()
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
        self.setFixedSize(76, 76)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._state: AssistantState = AssistantState.IDLE
        self._silent_mode: bool = False
        self._bubbles_enabled: bool = True
        self._positioned: bool = False
        self._drag_start_global: QPoint | None = None
        self._drag_origin_pos: QPoint | None = None
        self._dragged: bool = False

        self.bubble = SpeechBubblePopup()
        self.bubble.confirmation_responded.connect(self.confirmation_responded.emit)

        self._menu = QMenu(self)
        self._action_listen = self._menu.addAction("Ouvir Comando")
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

    def set_state(self, state: AssistantState) -> None:
        self._state = state
        self.setToolTip(_STATE_TOOLTIPS.get(state, "Panda"))
        self.update()
        if self._bubbles_enabled and self.isVisible():
            if state == AssistantState.LISTENING:
                self.show_bubble("Estou ouvindo...", title="Panda", timeout_ms=4000)
            elif state == AssistantState.INTERPRETING:
                self.show_bubble("Pensando...", title="Panda", timeout_ms=4000)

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

    def apply_result(self, result: PipelineResult) -> None:
        if not self._bubbles_enabled or not self.isVisible():
            return
        token = (
            result.confirmation_token
            if result.status == "confirmation_required" and result.confirmation_token
            else None
        )
        title = "Confirmação" if token else "Panda"
        if result.status == "error":
            title = "Panda — Aviso"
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
        if not self._positioned:
            self.position_bottom_right()
        super().showEvent(event)  # type: ignore[arg-type]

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
                self.move(self._drag_origin_pos + delta)
                if self.bubble.isVisible():
                    self.bubble._position_near(self)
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

    def paintEvent(self, event: object) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(4, 4, self.width() - 8, self.height() - 8)
        ring_color = QColor(_STATE_RING_COLORS.get(self._state, "#10b981"))

        # Fundo escuro circular com anel de status
        painter.setBrush(QColor("#0f172a"))
        painter.setPen(QPen(ring_color, 3.0))
        painter.drawEllipse(rect)

        cx = rect.center().x()
        cy = rect.center().y()

        # Orelhas do Panda
        painter.setBrush(QColor("#1e293b"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(cx - 21, cy - 22, 13, 13))
        painter.drawEllipse(QRectF(cx + 8, cy - 22, 13, 13))

        # Cabeça branca
        painter.setBrush(QColor("#f8fafc"))
        painter.drawEllipse(QRectF(cx - 19, cy - 17, 38, 34))

        # Manchas dos olhos
        painter.setBrush(QColor("#0f172a"))
        painter.drawEllipse(QRectF(cx - 12, cy - 7, 9, 10))
        painter.drawEllipse(QRectF(cx + 3, cy - 7, 9, 10))

        # Brilho nos olhos
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QRectF(cx - 9, cy - 4, 3.5, 3.5))
        painter.drawEllipse(QRectF(cx + 6, cy - 4, 3.5, 3.5))

        # Focinho / nariz
        painter.setBrush(QColor("#0f172a"))
        painter.drawEllipse(QRectF(cx - 3.5, cy + 3, 7, 4.5))


__all__ = ["FloatingAvatarWidget", "SpeechBubblePopup"]
