"""Janelas flutuantes nativas PySide6 para exibição de texto e entrada rápida/seletor."""

from __future__ import annotations

from typing import Literal

from PySide6.QtCore import Qt, QTimer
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


def _center_on_primary_screen(widget: QWidget) -> None:
    screen = QApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    geo = widget.frameGeometry()
    geo.moveCenter(avail.center())
    widget.move(geo.topLeft())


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
        self.resize(640, 440)
        self._content = str(content or "")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        header = QLabel(title or "Texto")
        header.setObjectName("PageTitle")
        header.setTextFormat(Qt.TextFormat.PlainText)
        header.setWordWrap(True)
        layout.addWidget(header)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setPlainText(self._content)
        layout.addWidget(self.text_edit, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)

        self.copy_button = QPushButton("Copiar tudo")
        self.copy_button.setObjectName("PrimaryButton")
        self.copy_button.clicked.connect(self.copy_all)
        btn_row.addWidget(self.copy_button)

        self.close_button = QPushButton("Fechar")
        self.close_button.clicked.connect(self.reject)
        btn_row.addWidget(self.close_button)

        layout.addLayout(btn_row)
        _center_on_primary_screen(self)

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
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        label = QLabel(prompt or "Informe o valor:")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        layout.addWidget(label)

        input_row = QHBoxLayout()
        self.line_edit = QLineEdit()
        self.line_edit.setText(initial_text)
        self.line_edit.returnPressed.connect(self._on_confirm)
        input_row.addWidget(self.line_edit, 1)

        self.browse_button: QPushButton | None = None
        if mode in {"folder", "text"}:
            self.browse_button = QPushButton("Escolher pasta...")
            self.browse_button.clicked.connect(self._choose_folder)
            input_row.addWidget(self.browse_button)
        elif mode == "file":
            self.browse_button = QPushButton("Escolher arquivo...")
            self.browse_button.clicked.connect(self._choose_file)
            input_row.addWidget(self.browse_button)

        layout.addLayout(input_row)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)

        self.cancel_button = QPushButton("Cancelar")
        self.cancel_button.clicked.connect(self._on_cancel)
        btn_row.addWidget(self.cancel_button)

        self.confirm_button = QPushButton("Confirmar")
        self.confirm_button.setObjectName("PrimaryButton")
        self.confirm_button.setDefault(True)
        self.confirm_button.clicked.connect(self._on_confirm)
        btn_row.addWidget(self.confirm_button)

        layout.addLayout(btn_row)
        self.line_edit.setFocus()
        _center_on_primary_screen(self)

    def _choose_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Escolher pasta", self.line_edit.text().strip())
        if chosen:
            self.line_edit.setText(chosen)

    def _choose_file(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "Escolher arquivo", self.line_edit.text().strip())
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
