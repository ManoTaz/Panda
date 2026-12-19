"""Tela 5: Histórico de Comandos com pesquisa e filtro por status."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from panda.storage.models import CommandHistoryEntry
from panda.storage.repositories import HistoryRepo


def _format_timestamp(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.astimezone().strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return iso_str


class HistoryView(QWidget):
    """Tabela filtrável do histórico de comandos executados pelo Panda."""

    STATUS_FILTERS: tuple[tuple[str, str | None], ...] = (
        ("Todos os status", None),
        ("Sucesso (success)", "success"),
        ("Resposta direta (reply)", "reply"),
        ("Aguardando Confirmação", "awaiting_confirmation"),
        ("Aguardando Esclarecimento", "awaiting_clarification"),
        ("Cancelado (cancelled)", "cancelled"),
        ("Erro de Validação", "validation_error"),
        ("Erro de IA", "ai_error"),
        ("Erro de Execução", "execution_error"),
    )

    def __init__(self, history_repo: HistoryRepo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._history_repo = history_repo
        self._entries: list[CommandHistoryEntry] = []
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Histórico de Comandos")
        title.setObjectName("PageTitle")
        header.addWidget(title)
        header.addStretch(1)

        self.refresh_button = QPushButton("Atualizar")
        self.refresh_button.clicked.connect(self.refresh)
        header.addWidget(self.refresh_button)
        root.addLayout(header)

        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Pesquisar por entrada, transcrição ou resposta...")
        self.search_input.textChanged.connect(self.refresh)
        filter_row.addWidget(self.search_input, 1)

        self.status_combo = QComboBox()
        for label, value in self.STATUS_FILTERS:
            self.status_combo.addItem(label, value)
        self.status_combo.currentIndexChanged.connect(self.refresh)
        filter_row.addWidget(self.status_combo)
        root.addLayout(filter_row)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Data/Hora", "Origem", "Entrada", "Ações", "Status", "Confirmação", "Erro"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        root.addWidget(self.table, 1)

        detail_card = QFrame()
        detail_card.setObjectName("CardFrame")
        detail_layout = QVBoxLayout(detail_card)
        detail_layout.setContentsMargins(12, 10, 12, 10)
        detail_layout.setSpacing(6)

        detail_caption = QLabel("Detalhes do Registro Selecionado")
        detail_caption.setObjectName("MutedLabel")
        detail_layout.addWidget(detail_caption)

        self.detail_text = QTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setMaximumHeight(110)
        self.detail_text.setPlaceholderText("Selecione uma linha para visualizar a resposta completa e metadados.")
        detail_layout.addWidget(self.detail_text)
        root.addWidget(detail_card)

    def refresh(self) -> None:
        search_term = self.search_input.text().strip() or None
        status_filter = self.status_combo.currentData()
        self._entries = self._history_repo.list_recent(
            limit=200,
            status=status_filter,
            search=search_term,
        )

        self.table.setRowCount(len(self._entries))
        for row_idx, entry in enumerate(self._entries):
            ts_item = QTableWidgetItem(_format_timestamp(entry.created_at))
            ts_item.setData(Qt.ItemDataRole.UserRole, entry.id)
            self.table.setItem(row_idx, 0, ts_item)
            self.table.setItem(row_idx, 1, QTableWidgetItem(entry.source))
            self.table.setItem(row_idx, 2, QTableWidgetItem(entry.raw_input or entry.transcript or ""))

            action_names = [
                str(act.get("name", ""))
                for act in entry.actions
                if isinstance(act, dict) and act.get("name")
            ]
            self.table.setItem(row_idx, 3, QTableWidgetItem(", ".join(action_names) or "—"))
            self.table.setItem(row_idx, 4, QTableWidgetItem(entry.status))
            self.table.setItem(row_idx, 5, QTableWidgetItem(entry.confirmation_state))
            self.table.setItem(row_idx, 6, QTableWidgetItem(entry.error_message or ""))

    def _on_selection_changed(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._entries):
            return
        entry = self._entries[row]
        lines = [
            f"ID: {entry.id} | Origem: {entry.source} | Duração: {entry.duration_ms} ms",
            f"Entrada: {entry.raw_input}",
        ]
        if entry.transcript is not None:
            lines.append(f"Transcrição: {entry.transcript}")
        lines.append(f"Resposta: {entry.assistant_response}")
        if entry.error_message:
            lines.append(f"Erro: {entry.error_message}")
        self.detail_text.setPlainText("\n".join(lines))


__all__ = ["HistoryView"]
