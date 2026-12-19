"""Tema escuro moderno e ícone programático do Panda para PySide6."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPen, QPixmap

PALETTE = {
    "bg_root": "#12151b",
    "bg_sidebar": "#171b23",
    "bg_card": "#1d222c",
    "bg_input": "#141820",
    "bg_hover": "#252c38",
    "border": "#2b3342",
    "border_focus": "#4c8bf5",
    "text_primary": "#e8edf5",
    "text_secondary": "#9aa6b8",
    "accent": "#4c8bf5",
    "accent_hover": "#5f98f7",
    "accent_pressed": "#3a75d8",
    "success": "#2ea043",
    "warning": "#d29922",
    "danger": "#da3633",
    "danger_hover": "#e5534b",
}


def build_app_stylesheet() -> str:
    """Retorna a folha de estilos QSS com tema escuro limpo e discreto."""
    p = PALETTE
    return f"""
    QWidget {{
        background-color: {p['bg_root']};
        color: {p['text_primary']};
        font-family: "Segoe UI", "Inter", sans-serif;
        font-size: 13px;
    }}

    QMainWindow {{
        background-color: {p['bg_root']};
    }}

    QFrame#SidebarFrame {{
        background-color: {p['bg_sidebar']};
        border-right: 1px solid {p['border']};
    }}

    QLabel#BrandTitle {{
        font-size: 18px;
        font-weight: 700;
        color: {p['text_primary']};
        background: transparent;
    }}

    QLabel#BrandSubtitle {{
        font-size: 11px;
        color: {p['text_secondary']};
        background: transparent;
    }}

    QLabel#PageTitle {{
        font-size: 19px;
        font-weight: 600;
        color: {p['text_primary']};
        background: transparent;
    }}

    QLabel#MutedLabel {{
        color: {p['text_secondary']};
        background: transparent;
    }}

    QLabel#FeedbackSuccess {{
        color: #56d364;
        background-color: #16261d;
        border: 1px solid #2ea043;
        border-radius: 6px;
        padding: 6px 10px;
    }}

    QLabel#FeedbackError {{
        color: #ff7b72;
        background-color: #2b1619;
        border: 1px solid #da3633;
        border-radius: 6px;
        padding: 6px 10px;
    }}

    QLabel#FeedbackWarning {{
        color: #e3b341;
        background-color: #292112;
        border: 1px solid #d29922;
        border-radius: 6px;
        padding: 6px 10px;
    }}

    QListWidget#SidebarNav {{
        background-color: transparent;
        border: none;
        outline: none;
        padding: 4px 6px;
    }}

    QListWidget#SidebarNav::item {{
        padding: 10px 12px;
        margin: 2px 0px;
        border-radius: 8px;
        color: {p['text_secondary']};
        font-weight: 500;
    }}

    QListWidget#SidebarNav::item:hover {{
        background-color: {p['bg_hover']};
        color: {p['text_primary']};
    }}

    QListWidget#SidebarNav::item:selected {{
        background-color: {p['accent']};
        color: #ffffff;
        font-weight: 600;
    }}

    QFrame#CardFrame, QGroupBox {{
        background-color: {p['bg_card']};
        border: 1px solid {p['border']};
        border-radius: 10px;
    }}

    QGroupBox {{
        margin-top: 10px;
        padding: 14px 12px 12px 12px;
        font-weight: 600;
    }}

    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 12px;
        padding: 0 6px;
        color: {p['text_primary']};
        background-color: {p['bg_root']};
    }}

    QFrame#ConfirmationCard {{
        background-color: #241e14;
        border: 1px solid {p['warning']};
        border-radius: 10px;
    }}

    QFrame#ClarificationCard {{
        background-color: #162030;
        border: 1px solid {p['accent']};
        border-radius: 10px;
    }}

    QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background-color: {p['bg_input']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        padding: 6px 9px;
        color: {p['text_primary']};
        selection-background-color: {p['accent']};
    }}

    QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus,
    QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 1px solid {p['border_focus']};
    }}

    QComboBox::drop-down {{
        border: none;
        width: 22px;
    }}

    QComboBox QAbstractItemView {{
        background-color: {p['bg_card']};
        border: 1px solid {p['border']};
        selection-background-color: {p['accent']};
        color: {p['text_primary']};
    }}

    QPushButton {{
        background-color: {p['bg_hover']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        padding: 7px 14px;
        color: {p['text_primary']};
        font-weight: 500;
    }}

    QPushButton:hover {{
        background-color: #2e3645;
        border-color: #3d485c;
    }}

    QPushButton:pressed {{
        background-color: #1c222b;
    }}

    QPushButton:disabled {{
        color: #636e7b;
        background-color: #181c23;
        border-color: #222834;
    }}

    QPushButton#PrimaryButton {{
        background-color: {p['accent']};
        border: 1px solid {p['accent']};
        color: #ffffff;
        font-weight: 600;
    }}

    QPushButton#PrimaryButton:hover {{
        background-color: {p['accent_hover']};
        border-color: {p['accent_hover']};
    }}

    QPushButton#PrimaryButton:pressed {{
        background-color: {p['accent_pressed']};
    }}

    QPushButton#DangerButton {{
        background-color: {p['danger']};
        border: 1px solid {p['danger']};
        color: #ffffff;
        font-weight: 600;
    }}

    QPushButton#DangerButton:hover {{
        background-color: {p['danger_hover']};
        border-color: {p['danger_hover']};
    }}

    QPushButton#SuccessButton {{
        background-color: {p['success']};
        border: 1px solid {p['success']};
        color: #ffffff;
        font-weight: 600;
    }}

    QTableWidget, QListWidget {{
        background-color: {p['bg_input']};
        border: 1px solid {p['border']};
        border-radius: 8px;
        gridline-color: {p['border']};
        alternate-background-color: #171c25;
    }}

    QTableWidget::item, QListWidget::item {{
        padding: 5px 8px;
    }}

    QTableWidget::item:selected, QListWidget::item:selected {{
        background-color: #253b5e;
        color: #ffffff;
    }}

    QHeaderView::section {{
        background-color: {p['bg_card']};
        color: {p['text_secondary']};
        border: none;
        border-bottom: 1px solid {p['border']};
        border-right: 1px solid {p['border']};
        padding: 6px 8px;
        font-weight: 600;
    }}

    QCheckBox {{
        spacing: 8px;
        background: transparent;
    }}

    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 4px;
        border: 1px solid {p['border']};
        background-color: {p['bg_input']};
    }}

    QCheckBox::indicator:checked {{
        background-color: {p['accent']};
        border-color: {p['accent']};
    }}

    QScrollArea {{
        border: none;
        background: transparent;
    }}

    QScrollBar:vertical {{
        background: {p['bg_root']};
        width: 10px;
        border-radius: 5px;
    }}

    QScrollBar::handle:vertical {{
        background: #303846;
        min-height: 24px;
        border-radius: 5px;
    }}

    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    """


def create_panda_icon(size: int = 64) -> QIcon:
    """Gera o ícone do Panda programaticamente via QPainter sem ativos externos."""
    icon = QIcon()
    for px_size in (16, 24, 32, size):
        pixmap = QPixmap(px_size, px_size)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        s = float(px_size)
        # Fundo circular escuro discreto com borda azul sutil
        painter.setPen(QPen(QColor("#4c8bf5"), max(1.0, s * 0.045)))
        painter.setBrush(QBrush(QColor("#1a1f28")))
        margin = s * 0.05
        painter.drawEllipse(QRectF(margin, margin, s - 2 * margin, s - 2 * margin))

        # Orelhas pretas
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#0d1015")))
        ear_r = s * 0.14
        painter.drawEllipse(QPointF(s * 0.27, s * 0.29), ear_r, ear_r)
        painter.drawEllipse(QPointF(s * 0.73, s * 0.29), ear_r, ear_r)

        # Cabeça branca suave
        painter.setBrush(QBrush(QColor("#f3f6fb")))
        painter.drawEllipse(QRectF(s * 0.20, s * 0.24, s * 0.60, s * 0.56))

        # Manchas escuras dos olhos
        painter.setBrush(QBrush(QColor("#161b22")))
        painter.save()
        painter.translate(s * 0.37, s * 0.48)
        painter.rotate(-18)
        painter.drawEllipse(QPointF(0, 0), s * 0.085, s * 0.105)
        painter.restore()

        painter.save()
        painter.translate(s * 0.63, s * 0.48)
        painter.rotate(18)
        painter.drawEllipse(QPointF(0, 0), s * 0.085, s * 0.105)
        painter.restore()

        # Brilho dos olhos
        painter.setBrush(QBrush(QColor("#ffffff")))
        eye_dot = max(1.0, s * 0.032)
        painter.drawEllipse(QPointF(s * 0.38, s * 0.46), eye_dot, eye_dot)
        painter.drawEllipse(QPointF(s * 0.62, s * 0.46), eye_dot, eye_dot)

        # Nariz e sorriso sutil
        painter.setBrush(QBrush(QColor("#161b22")))
        painter.drawEllipse(QPointF(s * 0.50, s * 0.60), s * 0.06, s * 0.04)

        painter.end()
        icon.addPixmap(pixmap)

    return icon


__all__ = ["PALETTE", "build_app_stylesheet", "create_panda_icon"]
