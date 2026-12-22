"""Janelas flutuantes nativas PySide6 (Noir Sanctuary) para exibição de texto e entrada rápida."""

from __future__ import annotations

from typing import Literal

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from panda.gui.theme import (
    apply_windows_backdrop,
    create_bamboo_accent_pixmap,
    create_panda_icon,
    make_icon_button,
    make_noir_card,
    make_shortcut_chip,
)


def _center_on_primary_screen(widget: QWidget) -> None:
    screen = QApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    geo = widget.frameGeometry()
    geo.moveCenter(avail.center())
    widget.move(geo.topLeft())


def _paint_noir_dialog_backdrop(dialog: QDialog) -> None:
    """Pinta fundo obsidian com halo radial verde-menta suave (#70f4b1)."""
    painter = QPainter(dialog)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    w = float(dialog.width())
    h = float(dialog.height())

    base = QLinearGradient(0.0, 0.0, w, h)
    base.setColorAt(0.0, QColor("#06090a"))
    base.setColorAt(0.5, QColor("#0a1010"))
    base.setColorAt(1.0, QColor("#060809"))
    painter.fillRect(dialog.rect(), base)

    orb1 = QRadialGradient(QPointF(w * 0.14, h * 0.12), max(w, h) * 0.65)
    orb1.setColorAt(0.0, QColor(112, 244, 177, 44))
    orb1.setColorAt(0.5, QColor(69, 230, 149, 14))
    orb1.setColorAt(1.0, QColor(0, 0, 0, 0))
    painter.fillRect(dialog.rect(), orb1)

    orb2 = QRadialGradient(QPointF(w * 0.88, h * 0.88), max(w, h) * 0.55)
    orb2.setColorAt(0.0, QColor(69, 230, 149, 34))
    orb2.setColorAt(1.0, QColor(0, 0, 0, 0))
    painter.fillRect(dialog.rect(), orb2)
    painter.end()


def _make_brand_badge(kicker_text: str) -> QHBoxLayout:
    """Linha de identificação sutil com ícone da pandinha + folha de bambu + rótulo."""
    row = QHBoxLayout()
    row.setSpacing(8)
    icon_lbl = QLabel()
    icon_lbl.setPixmap(create_panda_icon(24).pixmap(24, 24))
    icon_lbl.setFixedSize(24, 24)
    icon_lbl.setStyleSheet("background: transparent;")
    row.addWidget(icon_lbl)

    bamboo = QLabel()
    bamboo.setPixmap(create_bamboo_accent_pixmap(12))
    bamboo.setFixedSize(12, 12)
    bamboo.setStyleSheet("background: transparent;")
    row.addWidget(bamboo)

    kicker = QLabel(kicker_text.upper())
    kicker.setStyleSheet(
        "font-size: 10px; font-weight: 700; letter-spacing: 0.9px; "
        "color: #70f4b1; background: transparent;"
    )
    row.addWidget(kicker)
    row.addStretch(1)
    return row


class TextDisplayDialog(QDialog):
    """Janela flutuante para exibir textos, resumos, códigos ou receitas para leitura e cópia."""

    def __init__(
        self,
        title: str,
        content: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle(title or "Panda — Texto")
        self.setWindowIcon(create_panda_icon())
        self.resize(640, 440)
        self._content = str(content or "")
        apply_windows_backdrop(self, enabled=False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        card, body = make_noir_card(margins=(18, 16, 18, 16), spacing=10)
        body.addLayout(_make_brand_badge("Panda · Leitura"))

        header = QLabel(title or "Texto")
        header.setObjectName("PageTitle")
        header.setTextFormat(Qt.TextFormat.PlainText)
        header.setWordWrap(True)
        header.setStyleSheet("font-size: 17px; font-weight: 600; color: #f3f6f5; background: transparent;")
        body.addWidget(header)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setPlainText(self._content)
        self.text_edit.setStyleSheet(
            "QPlainTextEdit { background-color: #090d0c; border: 1px solid rgba(255, 255, 255, 0.10); "
            "border-radius: 10px; padding: 10px 12px; color: #e8f0ed; font-size: 13px; }"
        )
        body.addWidget(self.text_edit, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addWidget(make_shortcut_chip("Esc"), 0, Qt.AlignmentFlag.AlignVCenter)
        btn_row.addStretch(1)

        self.close_button = QPushButton("Fechar")
        self.close_button.setMinimumHeight(34)
        self.close_button.clicked.connect(self.reject)
        btn_row.addWidget(self.close_button)

        self.copy_button = QPushButton("Copiar tudo")
        self.copy_button.setObjectName("PrimaryButton")
        self.copy_button.setMinimumHeight(34)
        self.copy_button.clicked.connect(self.copy_all)
        btn_row.addWidget(self.copy_button)

        body.addLayout(btn_row)
        layout.addWidget(card, 1)
        _center_on_primary_screen(self)

    def paintEvent(self, event) -> None:  # noqa: N802
        _paint_noir_dialog_backdrop(self)
        super().paintEvent(event)

    def copy_all(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._content)
        self.copy_button.setText("Copiado!")
        QTimer.singleShot(1800, self, self._reset_copy_label)

    def _reset_copy_label(self) -> None:
        self.copy_button.setText("Copiar tudo")


class QuickInputDialog(QDialog):
    """Janela flutuante compacta para digitar/colar texto ou escolher pasta/arquivo."""

    def __init__(
        self,
        prompt: str,
        *,
        mode: Literal["text", "folder", "file"] = "text",
        initial_text: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self._mode = mode
        self._result_value: str | None = None
        self.setWindowTitle("Panda — Entrada rápida")
        self.setWindowIcon(create_panda_icon())
        self.setMinimumWidth(480)
        apply_windows_backdrop(self, enabled=False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        card, body = make_noir_card(margins=(18, 16, 18, 16), spacing=12)
        body.addLayout(_make_brand_badge("Panda · Entrada rápida"))

        label = QLabel(prompt or "Informe o valor:")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setStyleSheet("font-size: 14px; font-weight: 500; color: #f3f6f5; background: transparent;")
        body.addWidget(label)

        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        self.line_edit = QLineEdit()
        self.line_edit.setMinimumHeight(36)
        self.line_edit.setText(initial_text)
        self.line_edit.returnPressed.connect(self._on_confirm)
        input_row.addWidget(self.line_edit, 1)

        self.browse_button: QPushButton | None = None
        if mode in {"folder", "text"}:
            self.browse_button = make_icon_button(
                "folder", "Escolher pasta...", color="#70f4b1", size=(36, 36)
            )
            self.browse_button.clicked.connect(self._choose_folder)
            input_row.addWidget(self.browse_button)
        elif mode == "file":
            self.browse_button = make_icon_button(
                "folder", "Escolher arquivo...", color="#70f4b1", size=(36, 36)
            )
            self.browse_button.clicked.connect(self._choose_file)
            input_row.addWidget(self.browse_button)

        body.addLayout(input_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addWidget(make_shortcut_chip("Enter"), 0, Qt.AlignmentFlag.AlignVCenter)
        btn_row.addStretch(1)

        self.cancel_button = QPushButton("Cancelar")
        self.cancel_button.setMinimumHeight(34)
        self.cancel_button.clicked.connect(self._on_cancel)
        btn_row.addWidget(self.cancel_button)

        self.confirm_button = QPushButton("Confirmar")
        self.confirm_button.setObjectName("PrimaryButton")
        self.confirm_button.setDefault(True)
        self.confirm_button.setMinimumHeight(34)
        self.confirm_button.clicked.connect(self._on_confirm)
        btn_row.addWidget(self.confirm_button)

        body.addLayout(btn_row)
        layout.addWidget(card, 1)
        self.line_edit.setFocus()
        _center_on_primary_screen(self)

    def paintEvent(self, event) -> None:  # noqa: N802
        _paint_noir_dialog_backdrop(self)
        super().paintEvent(event)

    def _choose_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Escolher pasta", self.line_edit.text().strip()
        )
        if chosen:
            self.line_edit.setText(chosen)

    def _choose_file(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Escolher arquivo", self.line_edit.text().strip()
        )
        if chosen:
            self.line_edit.setText(chosen)

    def _on_confirm(self) -> None:
        self._result_value = self.line_edit.text()
        self.accept()

    def _on_cancel(self) -> None:
        self._result_value = None
        self.reject()

    def result_text(self) -> str | None:
        return self._result_value


__all__ = ["QuickInputDialog", "TextDisplayDialog"]
