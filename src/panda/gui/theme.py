"""Tema vidro escuro (preto, branco e verde menta) e ícone programático da Panda."""

from __future__ import annotations

import ctypes
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

PALETTE = {
    "bg_root": "#0b0e0f",
    "bg_sidebar": "#101415",
    "bg_card": "#151a1c",
    "bg_card_alt": "#1a2023",
    "bg_input": "#0e1213",
    "bg_hover": "#20272a",
    "border": "#262f33",
    "border_strong": "#344147",
    "border_focus": "#70f4b1",
    "text_primary": "#f3f6f5",
    "text_secondary": "#9aa8a3",
    "text_muted": "#687671",
    "accent": "#70f4b1",
    "accent_hover": "#8ff7c2",
    "accent_pressed": "#45e695",
    "accent_text": "#081412",
    "accent_soft": "rgba(112, 244, 177, 0.14)",
    "accent_soft_border": "rgba(112, 244, 177, 0.38)",
    "success": "#34d399",
    "success_bg": "rgba(52, 211, 153, 0.13)",
    "warning": "#fbbf24",
    "warning_bg": "rgba(251, 191, 36, 0.12)",
    "danger": "#f87171",
    "danger_hover": "#fca5a5",
    "danger_bg": "rgba(248, 113, 113, 0.13)",
}


def apply_windows_backdrop(widget: QWidget, *, enabled: bool = True, style: str = "acrylic") -> bool:
    """Aplica modo escuro e backdrop Acrylic/Mica via DWM no Windows 11 com fallback seguro."""
    if sys.platform != "win32":
        return False
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        dwmapi = ctypes.windll.dwmapi

        # Barra de título escura (Win10 2004+ / Win11)
        dark_val = ctypes.c_int(1)
        for attr in (20, 19):
            res = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_int(attr),
                ctypes.byref(dark_val),
                ctypes.sizeof(dark_val),
            )
            if res == 0:
                break

        # DWMWA_SYSTEMBACKDROP_TYPE (Win11 22H2+): 1=None, 2=Mica, 3=Acrylic, 4=Tabbed
        backdrop_type = 1
        if enabled:
            backdrop_type = 3 if style == "acrylic" else 2
        backdrop_val = ctypes.c_int(backdrop_type)
        res = dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_int(38),
            ctypes.byref(backdrop_val),
            ctypes.sizeof(backdrop_val),
        )

        # Cantos arredondados nativos no Windows 11 (DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2)
        corner_val = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_int(33),
            ctypes.byref(corner_val),
            ctypes.sizeof(corner_val),
        )
        return res == 0
    except Exception:
        return False


def _ensure_arrow_icons() -> tuple[str, str]:
    """Gera duas setas triangulares nítidas (cima/baixo) em arquivo temporário para o QSS."""
    out_dir = Path(tempfile.gettempdir()) / "panda_ui_icons"
    out_dir.mkdir(parents=True, exist_ok=True)
    up_path = out_dir / "arrow_up_v1.png"
    down_path = out_dir / "arrow_down_v1.png"

    for path, points in (
        (up_path, [(5.0, 2.5), (9.0, 7.5), (1.0, 7.5)]),
        (down_path, [(1.0, 2.5), (9.0, 2.5), (5.0, 7.5)]),
    ):
        if not path.exists():
            pm = QPixmap(10, 10)
            pm.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pm)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            tri = QPainterPath()
            tri.moveTo(*points[0])
            tri.lineTo(*points[1])
            tri.lineTo(*points[2])
            tri.closeSubpath()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor("#cbd5d2")))
            painter.drawPath(tri)
            painter.end()
            pm.save(str(path))

    return up_path.as_posix(), down_path.as_posix()


def build_app_stylesheet(*, glass: bool = False) -> str:
    """Retorna a folha de estilos QSS em vidro escuro (preto, branco e verde menta)."""
    p = PALETTE
    arrow_up_url, arrow_down_url = _ensure_arrow_icons()
    root_bg = "rgba(11, 14, 15, 0.80)" if glass else p["bg_root"]
    sidebar_bg = "rgba(15, 19, 21, 0.78)" if glass else p["bg_sidebar"]
    card_bg = "rgba(21, 26, 28, 0.68)" if glass else p["bg_card"]
    input_bg = "rgba(7, 11, 10, 0.92)" if glass else "#090d0c"
    border_subtle = "rgba(255, 255, 255, 0.09)" if glass else p["border"]
    border_hover = "rgba(255, 255, 255, 0.16)" if glass else p["border_strong"]
    hover_bg = "rgba(255, 255, 255, 0.07)" if glass else p["bg_hover"]
    alt_row_bg = "rgba(255, 255, 255, 0.025)" if glass else "#121719"
    scrollbar_bg = "transparent" if glass else p["bg_root"]

    return f"""
    QWidget {{
        background-color: {p['bg_root']};
        color: {p['text_primary']};
        font-family: "Segoe UI", "Inter", sans-serif;
        font-size: 13px;
    }}

    QMainWindow {{
        background-color: {root_bg};
    }}

    QWidget#MainContentArea {{
        background-color: transparent;
    }}

    QStackedWidget {{
        background-color: transparent;
    }}

    QStackedWidget > QWidget {{
        background-color: transparent;
    }}

    QLabel {{
        background-color: transparent;
    }}

    QFrame#SidebarFrame {{
        background-color: {sidebar_bg};
        border-right: 1px solid {border_subtle};
    }}

    QFrame#TopHeaderFrame {{
        background-color: rgba(9, 13, 13, 0.86);
        border-bottom: 1px solid rgba(255, 255, 255, 0.09);
    }}

    QFrame#CommandBarShell {{
        background-color: rgba(6, 10, 11, 0.72);
        border: 1px solid rgba(255, 255, 255, 0.14);
        border-radius: 17px;
    }}

    QFrame#CommandBarShell:hover {{
        border: 1px solid rgba(112, 244, 177, 0.42);
    }}

    QLineEdit#GlobalCommandBar {{
        background-color: transparent;
        border: none;
        padding: 4px 4px;
        color: {p['text_primary']};
        font-size: 13px;
    }}

    QLineEdit#GlobalCommandBar:focus {{
        border: none;
        background-color: transparent;
    }}

    QListWidget#TopPillNav {{
        background-color: transparent;
        border: none;
        outline: none;
        padding: 0px;
    }}

    QListWidget#TopPillNav::item {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 13px;
        padding: 5px 8px;
        margin-right: 1px;
        color: {p['text_secondary']};
        font-weight: 500;
        font-size: 11px;
    }}

    QListWidget#TopPillNav::item:hover {{
        background-color: rgba(255, 255, 255, 0.08);
        color: {p['text_primary']};
    }}

    QListWidget#TopPillNav::item:selected {{
        background-color: {p['accent_soft']};
        border: 1px solid {p['accent_soft_border']};
        color: {p['text_primary']};
        font-weight: 600;
    }}

    QFrame#HeroCard {{
        background-color: rgba(11, 18, 16, 0.88);
        border: 1px solid rgba(112, 244, 177, 0.32);
        border-radius: 22px;
    }}

    QLabel#ShortcutHint {{
        background-color: rgba(255, 255, 255, 0.08);
        border: 1px solid rgba(255, 255, 255, 0.14);
        border-radius: 5px;
        padding: 0px 7px;
        color: {p['text_secondary']};
        font-size: 10px;
        font-weight: 600;
    }}

    QFrame#SidebarDivider {{
        background-color: {border_subtle};
        max-height: 1px;
        min-height: 1px;
        border: none;
    }}

    QLabel#BrandTitle {{
        font-size: 19px;
        font-weight: 700;
        color: {p['text_primary']};
        background: transparent;
        letter-spacing: 0.3px;
    }}

    QLabel#BrandSubtitle {{
        font-size: 11px;
        color: {p['accent']};
        background: transparent;
        font-weight: 500;
    }}

    QLabel#BrandIconLabel {{
        background: transparent;
    }}

    QLabel#PageTitle {{
        font-size: 20px;
        font-weight: 600;
        color: {p['text_primary']};
        background: transparent;
    }}

    QLabel#SectionTitle {{
        font-size: 14px;
        font-weight: 600;
        color: {p['accent']};
        background: transparent;
    }}

    QLabel#MutedLabel {{
        color: {p['text_secondary']};
        background: transparent;
    }}

    QLabel#DirtyBadge {{
        color: {p['accent']};
        background-color: {p['accent_soft']};
        border: 1px solid {p['accent_soft_border']};
        border-radius: 10px;
        padding: 3px 10px;
        font-size: 11px;
        font-weight: 600;
    }}

    QLabel#FeedbackSuccess {{
        color: #6ee7b7;
        background-color: {p['success_bg']};
        border: 1px solid {p['success']};
        border-radius: 8px;
        padding: 7px 12px;
    }}

    QLabel#FeedbackError {{
        color: #fca5a5;
        background-color: {p['danger_bg']};
        border: 1px solid {p['danger']};
        border-radius: 8px;
        padding: 7px 12px;
    }}

    QLabel#FeedbackWarning {{
        color: #fde68a;
        background-color: {p['warning_bg']};
        border: 1px solid {p['warning']};
        border-radius: 8px;
        padding: 7px 12px;
    }}

    QListWidget#SidebarNav {{
        background-color: transparent;
        border: none;
        outline: none;
        padding: 4px 6px;
    }}

    QListWidget#SidebarNav::item {{
        padding: 10px 14px;
        margin: 2px 0px;
        border-radius: 8px;
        border-left: 3px solid transparent;
        color: {p['text_secondary']};
        font-weight: 500;
    }}

    QListWidget#SidebarNav::item:hover {{
        background-color: {hover_bg};
        color: {p['text_primary']};
    }}

    QListWidget#SidebarNav::item:selected {{
        background-color: {p['accent_soft']};
        border-left: 3px solid {p['accent']};
        border-top-left-radius: 2px;
        border-bottom-left-radius: 2px;
        color: {p['text_primary']};
        font-weight: 600;
    }}

    QFrame#CardFrame, QGroupBox {{
        background-color: rgba(12, 17, 17, 0.86);
        border: 1px solid rgba(255, 255, 255, 0.11);
        border-radius: 18px;
    }}

    QFrame#StickyBar {{
        background-color: rgba(9, 13, 12, 0.86);
        border-top: 1px solid rgba(255, 255, 255, 0.08);
        border-radius: 0px;
    }}

    QGroupBox {{
        margin-top: 12px;
        padding: 16px 14px 14px 14px;
        font-weight: 600;
    }}

    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 14px;
        padding: 0 6px;
        color: {p['accent']};
        background-color: transparent;
    }}

    QFrame#ConfirmationCard {{
        background-color: rgba(46, 36, 16, 0.78);
        border: 1px solid {p['warning']};
        border-radius: 12px;
    }}

    QFrame#ClarificationCard {{
        background-color: {p['accent_soft']};
        border: 1px solid {p['accent']};
        border-radius: 12px;
    }}

    QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background-color: {input_bg};
        border: 1px solid {border_subtle};
        border-radius: 8px;
        padding: 6px 10px;
        color: {p['text_primary']};
        selection-background-color: {p['accent']};
        selection-color: {p['accent_text']};
    }}

    QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
        border: 1px solid {border_hover};
    }}

    QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus,
    QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 1px solid {p['border_focus']};
    }}

    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        border: none;
        width: 26px;
    }}

    QComboBox QLineEdit {{
        border: none;
        background: transparent;
        padding: 0px 2px;
        color: {p['text_primary']};
    }}

    QSpinBox::up-button, QDoubleSpinBox::up-button,
    QSpinBox::down-button, QDoubleSpinBox::down-button {{
        background-color: rgba(255, 255, 255, 0.05);
        border: none;
        border-left: 1px solid rgba(255, 255, 255, 0.10);
        width: 22px;
    }}

    QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
    QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
        background-color: rgba(112, 244, 177, 0.24);
    }}

    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
        image: url("{arrow_up_url}");
        width: 9px;
        height: 9px;
    }}

    QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
        image: url("{arrow_down_url}");
        width: 9px;
        height: 9px;
    }}

    QComboBox::down-arrow {{
        image: url("{arrow_down_url}");
        width: 10px;
        height: 10px;
        margin-right: 6px;
    }}

    QComboBox QAbstractItemView {{
        background-color: {p['bg_card_alt']};
        border: 1px solid {p['border_strong']};
        border-radius: 8px;
        padding: 4px;
        selection-background-color: {p['accent_soft']};
        selection-color: {p['text_primary']};
        color: {p['text_primary']};
        outline: none;
    }}

    QPushButton {{
        background-color: {hover_bg};
        border: 1px solid {border_subtle};
        border-radius: 8px;
        padding: 7px 14px;
        color: {p['text_primary']};
        font-weight: 500;
    }}

    QPushButton:hover {{
        background-color: rgba(255, 255, 255, 0.11);
        border-color: {border_hover};
    }}

    QPushButton:pressed {{
        background-color: rgba(255, 255, 255, 0.05);
    }}

    QPushButton:disabled {{
        color: {p['text_muted']};
        background-color: rgba(255, 255, 255, 0.025);
        border-color: rgba(255, 255, 255, 0.05);
    }}

    QPushButton#PrimaryButton {{
        background-color: {p['accent']};
        border: 1px solid {p['accent']};
        color: {p['accent_text']};
        font-weight: 700;
    }}

    QPushButton#PrimaryButton:hover {{
        background-color: {p['accent_hover']};
        border-color: {p['accent_hover']};
    }}

    QPushButton#PrimaryButton:pressed {{
        background-color: {p['accent_pressed']};
        border-color: {p['accent_pressed']};
    }}

    QPushButton#GhostButton {{
        background-color: transparent;
        border: 1px solid transparent;
        color: {p['accent']};
        font-weight: 600;
        padding: 6px 10px;
    }}

    QPushButton#GhostButton:hover {{
        background-color: {p['accent_soft']};
        border: 1px solid {p['accent_soft_border']};
    }}

    QPushButton#DangerButton {{
        background-color: {p['danger']};
        border: 1px solid {p['danger']};
        color: #140808;
        font-weight: 700;
    }}

    QPushButton#DangerButton:hover {{
        background-color: {p['danger_hover']};
        border-color: {p['danger_hover']};
    }}

    QPushButton#SuccessButton {{
        background-color: {p['success']};
        border: 1px solid {p['success']};
        color: #06150f;
        font-weight: 700;
    }}

    QTableWidget, QTableView, QListWidget {{
        background-color: {input_bg};
        border: 1px solid {border_subtle};
        border-radius: 10px;
        gridline-color: {border_subtle};
        alternate-background-color: {alt_row_bg};
        selection-background-color: #16332f;
        selection-color: {p['text_primary']};
        outline: none;
    }}

    QTableWidget::item, QTableView::item, QListWidget::item {{
        padding: 6px 9px;
    }}

    QTableWidget::item:selected, QTableWidget::item:selected:active, QTableWidget::item:selected:!active,
    QTableView::item:selected, QTableView::item:selected:active, QTableView::item:selected:!active,
    QListWidget::item:selected, QListWidget::item:selected:active, QListWidget::item:selected:!active {{
        background-color: #16332f;
        color: {p['text_primary']};
    }}

    QHeaderView::section {{
        background-color: {p['bg_card_alt']};
        color: {p['text_secondary']};
        border: none;
        border-bottom: 1px solid {border_subtle};
        border-right: 1px solid {border_subtle};
        padding: 7px 9px;
        font-weight: 600;
    }}

    QCheckBox {{
        spacing: 9px;
        background: transparent;
    }}

    QCheckBox::indicator {{
        width: 17px;
        height: 17px;
        border-radius: 5px;
        border: 1px solid {border_hover};
        background-color: {input_bg};
    }}

    QCheckBox::indicator:hover {{
        border-color: {p['accent']};
    }}

    QCheckBox::indicator:checked {{
        background-color: {p['accent']};
        border-color: {p['accent']};
    }}

    QSplitter {{
        background: transparent;
    }}

    QSplitter::handle {{
        background: transparent;
        height: 12px;
        margin: 0px;
    }}

    QSplitter::handle:hover {{
        background: rgba(112, 244, 177, 0.20);
        border-radius: 4px;
    }}

    QScrollArea {{
        border: none;
        background: transparent;
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 6px 2px 6px 2px;
        border: none;
    }}

    QScrollBar::handle:vertical {{
        background: rgba(255, 255, 255, 0.16);
        min-height: 36px;
        border-radius: 3px;
        border: none;
    }}

    QScrollBar::handle:vertical:hover {{
        background: rgba(112, 244, 177, 0.52);
    }}

    QScrollBar::handle:vertical:pressed {{
        background: rgba(112, 244, 177, 0.78);
    }}

    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
        width: 0px;
        background: none;
        border: none;
    }}

    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: transparent;
    }}

    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
        margin: 2px 6px 2px 6px;
        border: none;
    }}

    QScrollBar::handle:horizontal {{
        background: rgba(255, 255, 255, 0.16);
        min-width: 36px;
        border-radius: 3px;
        border: none;
    }}

    QScrollBar::handle:horizontal:hover {{
        background: rgba(112, 244, 177, 0.52);
    }}

    QScrollBar::handle:horizontal:pressed {{
        background: rgba(112, 244, 177, 0.78);
    }}

    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
        height: 0px;
        background: none;
        border: none;
    }}

    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: transparent;
    }}

    QToolTip {{
        background-color: {p['bg_card_alt']};
        color: {p['text_primary']};
        border: 1px solid {p['accent_soft_border']};
        border-radius: 6px;
        padding: 5px 8px;
    }}
    """


def create_panda_icon(size: int = 64) -> QIcon:
    """Gera o ícone do Panda programaticamente em preto, branco e verde menta."""
    icon = QIcon()
    for px_size in (16, 24, 32, size):
        pixmap = QPixmap(px_size, px_size)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        s = float(px_size)
        # Fundo circular grafite escuro com borda verde menta sutil
        painter.setPen(QPen(QColor(PALETTE["accent"]), max(1.0, s * 0.048)))
        painter.setBrush(QBrush(QColor("#101415")))
        margin = s * 0.05
        painter.drawEllipse(QRectF(margin, margin, s - 2 * margin, s - 2 * margin))

        # Orelhas pretas
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#090b0c")))
        ear_r = s * 0.14
        painter.drawEllipse(QPointF(s * 0.27, s * 0.29), ear_r, ear_r)
        painter.drawEllipse(QPointF(s * 0.73, s * 0.29), ear_r, ear_r)

        # Cabeça branca suave
        painter.setBrush(QBrush(QColor("#f3f6f5")))
        painter.drawEllipse(QRectF(s * 0.20, s * 0.24, s * 0.60, s * 0.56))

        # Manchas escuras dos olhos
        painter.setBrush(QBrush(QColor("#111517")))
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

        # Brilho sutil dos olhos (verde menta bem suave)
        painter.setBrush(QBrush(QColor("#d1fae5")))
        eye_dot = max(1.0, s * 0.032)
        painter.drawEllipse(QPointF(s * 0.38, s * 0.46), eye_dot, eye_dot)
        painter.drawEllipse(QPointF(s * 0.62, s * 0.46), eye_dot, eye_dot)

        # Nariz
        painter.setBrush(QBrush(QColor("#111517")))
        painter.drawEllipse(QPointF(s * 0.50, s * 0.60), s * 0.06, s * 0.04)

        painter.end()
        icon.addPixmap(pixmap)

    return icon


def create_lucide_icon(name: str, color: str = "#9aa8a3", size: int = 16) -> QIcon:
    """Biblioteca única de ícones vetoriais minimalistas (traço uniforme 1.6px, estilo Lucide)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    scale = size / 24.0
    painter.scale(scale, scale)

    pen = QPen(QColor(color), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if name == "status":
        path = QPainterPath()
        path.moveTo(3, 12)
        path.lineTo(7, 12)
        path.lineTo(10, 5)
        path.lineTo(14, 19)
        path.lineTo(17, 12)
        path.lineTo(21, 12)
        painter.drawPath(path)
    elif name == "apps":
        for rx, ry in ((4, 4), (14, 4), (4, 14), (14, 14)):
            painter.drawRoundedRect(QRectF(rx, ry, 6, 6), 1.5, 1.5)
    elif name == "sites":
        painter.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        painter.drawLine(QPointF(3.5, 12), QPointF(20.5, 12))
        painter.drawEllipse(QRectF(8.2, 3.5, 7.6, 17))
    elif name == "routines":
        path = QPainterPath()
        path.moveTo(13, 3)
        path.lineTo(5.5, 13)
        path.lineTo(11.5, 13)
        path.lineTo(11, 21)
        path.lineTo(18.5, 11)
        path.lineTo(12.5, 11)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "knowledge":
        painter.drawRoundedRect(QRectF(5, 3.5, 14, 17), 2, 2)
        painter.drawLine(QPointF(9, 8.5), QPointF(15, 8.5))
        painter.drawLine(QPointF(9, 12.5), QPointF(15, 12.5))
        painter.drawLine(QPointF(9, 16.5), QPointF(13, 16.5))
    elif name == "history":
        painter.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        painter.drawLine(QPointF(12, 7.5), QPointF(12, 12.2))
        painter.drawLine(QPointF(12, 12.2), QPointF(15.5, 14.5))
    elif name == "voice":
        painter.drawRoundedRect(QRectF(9, 3.5, 6, 10.5), 3, 3)
        painter.drawArc(QRectF(6, 7.5, 12, 9.5), 180 * 16, 180 * 16)
        painter.drawLine(QPointF(12, 17), QPointF(12, 20.5))
        painter.drawLine(QPointF(9, 20.5), QPointF(15, 20.5))
    elif name == "preferences":
        # Sliders horizontais uniformes
        for y_line, cx in ((7, 9), (12, 15), (17, 10)):
            painter.drawLine(QPointF(4, y_line), QPointF(20, y_line))
            painter.setBrush(QBrush(QColor("#0a0f10")))
            painter.drawEllipse(QPointF(cx, y_line), 2.1, 2.1)
            painter.setBrush(Qt.BrushStyle.NoBrush)
    elif name == "search":
        painter.drawEllipse(QRectF(4.5, 4.5, 11.5, 11.5))
        painter.drawLine(QPointF(14.5, 14.5), QPointF(19.5, 19.5))
    elif name == "plus":
        painter.drawLine(QPointF(12, 5), QPointF(12, 19))
        painter.drawLine(QPointF(5, 12), QPointF(19, 12))
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(3.5, 7)
        path.lineTo(9.5, 7)
        path.lineTo(11.5, 9.5)
        path.lineTo(20.5, 9.5)
        path.lineTo(20.5, 18.5)
        path.lineTo(3.5, 18.5)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "volume":
        path = QPainterPath()
        path.moveTo(4, 9.5)
        path.lineTo(8, 9.5)
        path.lineTo(12.5, 5.5)
        path.lineTo(12.5, 18.5)
        path.lineTo(8, 14.5)
        path.lineTo(4, 14.5)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawArc(QRectF(12, 8.5, 6, 7), -55 * 16, 110 * 16)
        painter.drawArc(QRectF(11.5, 6, 10, 12), -55 * 16, 110 * 16)
    elif name == "refresh":
        painter.drawArc(QRectF(4, 4, 16, 16), 35 * 16, 290 * 16)
        painter.drawLine(QPointF(19.5, 4.5), QPointF(19.5, 9.5))
        painter.drawLine(QPointF(14.5, 9.5), QPointF(19.5, 9.5))
    elif name == "download":
        painter.drawLine(QPointF(12, 4), QPointF(12, 15))
        painter.drawLine(QPointF(7.5, 11), QPointF(12, 15.5))
        painter.drawLine(QPointF(16.5, 11), QPointF(12, 15.5))
        painter.drawLine(QPointF(5, 19.5), QPointF(19, 19.5))
    elif name == "edit":
        path = QPainterPath()
        path.moveTo(15.5, 4.5)
        path.lineTo(19.5, 8.5)
        path.lineTo(8.5, 19.5)
        path.lineTo(4.5, 19.5)
        path.lineTo(4.5, 15.5)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "arrow_up":
        painter.drawLine(QPointF(12, 19), QPointF(12, 5))
        painter.drawLine(QPointF(6.5, 10.5), QPointF(12, 5))
        painter.drawLine(QPointF(17.5, 10.5), QPointF(12, 5))
    elif name == "arrow_down":
        painter.drawLine(QPointF(12, 5), QPointF(12, 19))
        painter.drawLine(QPointF(6.5, 13.5), QPointF(12, 19))
        painter.drawLine(QPointF(17.5, 13.5), QPointF(12, 19))
    elif name == "close":
        painter.drawLine(QPointF(6, 6), QPointF(18, 18))
        painter.drawLine(QPointF(18, 6), QPointF(6, 18))

    painter.end()
    return QIcon(pm)


def create_bamboo_accent_pixmap(size: int = 18) -> QPixmap:
    """Pequeno ícone minimalista de folha de bambu em verde menta."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = float(size)
    path = QPainterPath()
    path.moveTo(s * 0.22, s * 0.80)
    path.quadTo(s * 0.28, s * 0.22, s * 0.84, s * 0.18)
    path.quadTo(s * 0.78, s * 0.72, s * 0.22, s * 0.80)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(PALETTE["accent"])))
    painter.drawPath(path)

    painter.setPen(QPen(QColor("#081412"), max(1.0, s * 0.06)))
    painter.drawLine(QPointF(s * 0.25, s * 0.77), QPointF(s * 0.72, s * 0.30))
    painter.end()
    return pixmap


class ToggleSwitch(QCheckBox):
    """Switch arredondado em vidro escuro / verde menta 100% compatível com QCheckBox."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        text_w = fm.horizontalAdvance(self.text()) + 10 if self.text() else 0
        return QSize(38 + text_w, max(24, fm.height() + 6))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        track_w = 36.0
        track_h = 20.0
        y = (self.height() - track_h) / 2.0
        track_rect = QRectF(1.0, y, track_w, track_h)

        if self.isChecked():
            painter.setBrush(QBrush(QColor(PALETTE["accent"])))
            painter.setPen(QPen(QColor("#70f4b1"), 1.0))
        else:
            painter.setBrush(QBrush(QColor(255, 255, 255, 30)))
            painter.setPen(QPen(QColor(255, 255, 255, 42), 1.0))
        painter.drawRoundedRect(track_rect, track_h / 2.0, track_h / 2.0)

        knob_d = 14.0
        knob_x = track_rect.right() - knob_d - 3.0 if self.isChecked() else track_rect.left() + 3.0
        knob_y = y + (track_h - knob_d) / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#071311" if self.isChecked() else "#e2ebe8")))
        painter.drawEllipse(QRectF(knob_x, knob_y, knob_d, knob_d))

        if self.text():
            painter.setPen(QColor(PALETTE["text_primary"] if self.isEnabled() else PALETTE["text_muted"]))
            text_rect = QRectF(track_w + 10.0, 0.0, max(0.0, self.width() - track_w - 10.0), self.height())
            painter.drawText(
                text_rect,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                self.text(),
            )
        painter.end()


def make_noir_card(
    title: str | None = None,
    *,
    margins: tuple[int, int, int, int] = (18, 15, 18, 15),
    spacing: int = 10,
) -> tuple[QFrame, QVBoxLayout]:
    """Cria um card em vidro escuro (#0c1111) com folha de bambu e título em caixa alta."""
    card = QFrame()
    card.setObjectName("CardFrame")
    card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)

    if title:
        title_row = QHBoxLayout()
        title_row.setSpacing(7)
        bamboo = QLabel()
        bamboo.setPixmap(create_bamboo_accent_pixmap(13))
        bamboo.setFixedSize(13, 13)
        title_row.addWidget(bamboo)
        header = QLabel(title.upper())
        header.setStyleSheet(
            "font-size: 11px; font-weight: 700; letter-spacing: 0.9px; "
            "color: #70f4b1; background: transparent;"
        )
        title_row.addWidget(header)
        title_row.addStretch(1)
        layout.addLayout(title_row)

    body = QVBoxLayout()
    body.setSpacing(9)
    layout.addLayout(body)
    return card, body


def add_noir_kv_row(parent_layout: QVBoxLayout, label_text: str, control: QWidget) -> QHBoxLayout:
    """Linha limpa: rótulo à esquerda ↔ controle ou switch alinhado à direita."""
    row = QHBoxLayout()
    row.setSpacing(10)
    lbl = QLabel(label_text)
    lbl.setStyleSheet("color: #c7d4d0; background: transparent;")
    row.addWidget(lbl)
    row.addStretch(1)
    row.addWidget(control)
    parent_layout.addLayout(row)
    return row


def make_icon_button(
    icon_name: str,
    tooltip: str,
    *,
    color: str = "#cbd5d2",
    size: tuple[int, int] = (34, 32),
) -> QPushButton:
    """Botão compacto com ícone da biblioteca vetorial única e tooltip obrigatório."""
    btn = QPushButton()
    btn.setIcon(create_lucide_icon(icon_name, color, 15))
    btn.setToolTip(tooltip)
    btn.setFixedSize(size[0], size[1])
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


def make_shortcut_chip(text: str) -> QLabel:
    """Chip compacto (20px) para indicar atalho de teclado."""
    lbl = QLabel(text)
    lbl.setObjectName("ShortcutHint")
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setFixedHeight(20)
    lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return lbl


def configure_transparent_scroll_area(scroll: QWidget, container: QWidget, prefix: str) -> None:
    """Aplica transparência com seletor #ObjectName para nunca vazar para CardFrame filhos."""
    scroll.setObjectName(f"{prefix}Scroll")
    vp = scroll.viewport()  # type: ignore[attr-defined]
    vp.setObjectName(f"{prefix}Viewport")
    scroll.setStyleSheet(
        f"QScrollArea#{prefix}Scroll {{ background: transparent; border: none; }}"
        f"QWidget#{prefix}Viewport {{ background: transparent; }}"
    )
    container.setObjectName(f"{prefix}Content")
    container.setStyleSheet(f"QWidget#{prefix}Content {{ background: transparent; }}")


__all__ = [
    "PALETTE",
    "ToggleSwitch",
    "add_noir_kv_row",
    "apply_windows_backdrop",
    "build_app_stylesheet",
    "configure_transparent_scroll_area",
    "create_bamboo_accent_pixmap",
    "create_lucide_icon",
    "create_panda_icon",
    "make_icon_button",
    "make_noir_card",
    "make_shortcut_chip",
]
