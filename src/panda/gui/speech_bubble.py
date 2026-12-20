"""Balão independente com layout medido em coordenadas lógicas do monitor."""
from math import ceil

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QIcon, QPainter, QPen, QColor, QPixmap, QTextOption
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTextEdit, QWidget

from panda.core.orchestrator import AssistantState as State
from panda.gui.avatar_art import COLORS, badge

GAP = 12


def work_area(anchor: QWidget) -> QRect:
    screen = QApplication.screenAt(anchor.frameGeometry().center()) or anchor.screen()
    return screen.availableGeometry().adjusted(10, 10, -10, -10)


def place_bubble(area: QRect, anchor: QRect, desired: QSize) -> QRect:
    """Prefer vertical placements; if necessary constrain the scrolling viewport."""
    w, h = min(area.width(), desired.width()), min(area.height(), desired.height())
    x = anchor.right() - w + 1 if anchor.center().x() >= area.center().x() else anchor.left()
    x = max(area.left(), min(x, area.right()-w+1))
    y = max(area.top(), min(anchor.center().y()-h//2, area.bottom()-h+1))
    above = anchor.top() - GAP - area.top()
    below = area.bottom() - anchor.bottom() - GAP
    left = anchor.left() - GAP - area.left()
    right = area.right() - anchor.right() - GAP
    if above >= h:
        return QRect(x, anchor.top()-GAP-h, w, h)
    if below >= h:
        return QRect(x, anchor.bottom()+GAP+1, w, h)
    if max(left, right) >= min(w, 245) and (max(left, right) >= w or max(above, below) < 190):
        w = min(w, max(left, right))
        side = anchor.left()-GAP-w if left >= right else anchor.right()+GAP+1
        return QRect(side, y, w, h)
    h = max(1, min(h, max(above, below)))
    return QRect(x, anchor.top()-GAP-h if above >= below else anchor.bottom()+GAP+1, w, h)


class MessageText(QTextEdit):
    def text(self):
        return self.toPlainText()


class SpeechBubblePopup(QWidget):
    confirmation_responded = Signal(str, bool)
    writing_cancelled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._pending_token = None
        self._writing = False
        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self._fade_out)
        self._animation = QPropertyAnimation(self, b"windowOpacity", self)
        self._animation.setDuration(150)
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        self._animation.finished.connect(self._finish_fade)
        self._timeout = 0
        self._state = State.RESPONDING
        self.setStyleSheet("""
            QLabel, QTextEdit { background: transparent; border: none; padding: 0;
                                color: #f5f7fd; font: 15px "Segoe UI"; }
            QPushButton { border: none; background: transparent; color: #cbd4df;
                          font: 600 13px "Segoe UI"; padding: 0; border-radius: 8px; }
            QPushButton:hover { background: #3b4452; color: white; }
            QPushButton#BubbleCancel { background: #363e4c; color: #f4f7ff; border: 1px solid #515b6b; }
            QPushButton#BubbleCancel:hover { background: #465164; }
            QPushButton#BubbleConfirm { background: #ffd174; color: #171922; }
            QPushButton#BubbleConfirm:hover { background: #ffe1a1; }
            QScrollBar:vertical { width: 8px; margin: 0; background: transparent; }
            QScrollBar::handle:vertical { background: #677486; min-height: 20px; border-radius: 4px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
        """)
        self.title_label = QLabel(self)
        self.title_label.setTextFormat(Qt.PlainText)
        self.message_label = MessageText(self)
        self.message_label.setReadOnly(True)
        self.message_label.setAcceptRichText(False)
        self.message_label.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.message_label.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.message_label.document().setDocumentMargin(0)
        self.message_label.viewport().setAutoFillBackground(False)
        self.copy_button = QPushButton(self)
        self.copy_button.setToolTip("Copiar resposta")
        self.copy_button.setAccessibleName("Copiar resposta")
        self.copy_button.clicked.connect(self._copy)
        self._reset_copy = QTimer(self)
        self._reset_copy.setSingleShot(True)
        self._reset_copy.timeout.connect(self._copy_icon)
        self._copy_icon()
        self.close_button = QPushButton("×", self)
        self.close_button.setStyleSheet("font-size: 22px; font-weight: 400;")
        self.close_button.setAccessibleName("Fechar balão")
        self.close_button.clicked.connect(self._fade_out)
        self.confirm_button = QPushButton("Confirmar", self)
        self.cancel_button = QPushButton("Cancelar", self)
        self.confirm_button.setObjectName("BubbleConfirm")
        self.cancel_button.setObjectName("BubbleCancel")
        self.confirm_button.clicked.connect(self._approve)
        self.cancel_button.clicked.connect(self._decline)
        for button in self.findChildren(QPushButton):
            button.setCursor(Qt.PointingHandCursor)

    def _copy_icon(self):
        pixmap = QPixmap(40, 40)
        pixmap.fill(Qt.transparent)
        with QPainter(pixmap) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor("#c4cedc"), 3))
            p.drawRoundedRect(14, 14, 19, 21, 4, 4)
            p.drawPolyline([QPoint(8,26), QPoint(6,26), QPoint(6,6), QPoint(24,6), QPoint(24,9)])
        self.copy_button.setText("")
        self.copy_button.setIcon(QIcon(pixmap))
        self.copy_button.setIconSize(QSize(17, 17))

    def _copy(self):
        QApplication.clipboard().setText(self.message_label.text())
        self.copy_button.setIcon(QIcon())
        self.copy_button.setText("✓")
        self._reset_copy.start(1400)

    def _approve(self):
        self._respond(True)

    def _decline(self):
        if self._writing:
            self.hide()
            self.writing_cancelled.emit()
            return
        self._respond(False)

    def _respond(self, approved):
        token, self._pending_token = self._pending_token, None
        self.hide()
        if token:
            self.confirmation_responded.emit(token, approved)

    def _fade(self, target):
        self._animation.stop()
        self._animation.setStartValue(self.windowOpacity())
        self._animation.setEndValue(target)
        self._animation.start()

    def _fade_out(self):
        self._fade(0.0)

    def _finish_fade(self):
        if self._animation.endValue() == 0:
            self.hide()

    def hideEvent(self, event):
        self._animation.stop()
        self._auto_hide_timer.stop()
        super().hideEvent(event)

    def enterEvent(self, event):
        self._auto_hide_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._timeout and self.isVisible():
            self._auto_hide_timer.start(self._timeout)
        super().leaveEvent(event)

    def show_message(self, text, *, anchor_widget, title="Panda", confirmation_token=None,
                     timeout_ms=7000, writing=False):
        self._writing = writing
        self.cancel_button.setText("Interromper" if writing else "Cancelar")
        self._auto_hide_timer.stop()
        self._animation.stop()
        self._pending_token = confirmation_token
        confirm = bool(confirmation_token)
        self._state = (State.AWAITING_CONFIRMATION if confirm else
                       State.AWAITING_CLARIFICATION if title == "Uma dúvida" else State.RESPONDING)
        self.title_label.setText(title)
        self.title_label.setStyleSheet(f"font: 600 14px 'Segoe UI'; color: {COLORS[self._state]};")
        self._copy_icon()
        self.confirm_button.setVisible(confirm)
        self.cancel_button.setVisible(confirm or writing)
        self.message_label.setPlainText(text)
        self.ensurePolished()
        self._position_near(anchor_widget)
        self.message_label.verticalScrollBar().setValue(0)
        if not self.isVisible():
            self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self._position_near(anchor_widget)
        self._fade(1.0)
        self._timeout = 0 if confirm or timeout_ms <= 0 else max(timeout_ms, min(90000, 2200 + len(text)*58))
        if self._timeout and not self.underMouse():
            self._auto_hide_timer.start(self._timeout)

    def _position_near(self, anchor):
        area = work_area(anchor)
        rect = anchor.frameGeometry()
        confirm = bool(self._pending_token)
        footer = 50 if confirm or self._writing else 0
        width = min(356, area.width())
        doc = self.message_label.document()
        measurement = (doc.revision(), width, footer, self.logicalDpiY())
        if getattr(self, "_measurement", None) != measurement:
            self._measurement = measurement
            self._measure_doc = doc.clone()
            self._measure_doc.setTextWidth(max(1, width-44))
            self._height = min(400, ceil(self._measure_doc.size().height()) + 66 + footer)
        h = self._height
        target = place_bubble(area, rect, QSize(width, h))
        if target.width() < width:
            self._measure_doc.setTextWidth(max(1, target.width()-44))
            target = place_bubble(area, rect, QSize(target.width(), min(400, ceil(self._measure_doc.size().height())+66+footer)))
        self.setGeometry(target)
        w, h = target.width(), target.height()
        self.title_label.setGeometry(42, 8, w-116, 28)
        self.close_button.setGeometry(w-37, 7, 28, 28)
        self.copy_button.setGeometry(w-67, 7, 28, 28)
        self.message_label.setGeometry(16, 44, w-32, max(1, h-60-footer))
        half = (w-42)//2
        self.cancel_button.setGeometry(16, h-50, half, 34)
        self.confirm_button.setGeometry(26+half, h-50, half, 34)
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor("#526071"), 1))
            p.setBrush(QColor("#1c232f"))
            p.drawRoundedRect(self.rect().adjusted(1,1,-1,-1), 16, 16)
            p.translate(25,22)
            p.scale(0.8,0.8)
            badge(p, self._state, 0)
