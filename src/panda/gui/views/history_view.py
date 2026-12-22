"""Tela 5: Histórico de Comandos otimizado (Noir Sanctuary) com lista virtualizada e lazy detail."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from panda.gui.theme import create_bamboo_accent_pixmap
from panda.storage.repositories import HistoryRepo

_STATUS_LABELS: dict[str, tuple[str, str]] = {
    "success": ("Sucesso", "#34d399"),
    "reply": ("Resposta", "#70f4b1"),
    "awaiting_confirmation": ("Confirmação", "#fbbf24"),
    "awaiting_clarification": ("Esclarecimento", "#fbbf24"),
    "cancelled": ("Cancelado", "#9aa8a3"),
    "validation_error": ("Erro", "#f87171"),
    "ai_error": ("Erro de IA", "#f87171"),
    "execution_error": ("Erro", "#f87171"),
}

_SOURCE_LABELS: dict[str, str] = {
    "text": "Texto",
    "voice": "Voz",
}


def _format_short_time(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.astimezone().strftime("%d/%m %H:%M:%S")
    except ValueError:
        return iso_str


class _HistoryRowDelegate(QStyledItemDelegate):
    """Desenha cada registro como uma linha-cartão limpa (2 linhas + status colorido à direita)."""

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(max(200, option.rect.width()), 56)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        row = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(row, dict):
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(option.rect).adjusted(2, 3, -2, -3)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        if selected:
            painter.setBrush(QBrush(QColor(112, 244, 177, 30)))
            painter.setPen(QPen(QColor(112, 244, 177, 92), 1.0))
            painter.drawRoundedRect(rect, 11.0, 11.0)
        elif hovered:
            painter.setBrush(QBrush(QColor(255, 255, 255, 11)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 11.0, 11.0)
        else:
            # Divisória hairline sutil entre itens
            line_y = option.rect.bottom()
            painter.setPen(QPen(QColor(255, 255, 255, 16), 1.0))
            painter.drawLine(int(rect.left() + 10), line_y, int(rect.right() - 10), line_y)

        raw_status = row["status"]
        status_text, status_hex = _STATUS_LABELS.get(raw_status, (raw_status, "#9aa8a3"))

        # Status à direita (preserva a cor mesmo quando selecionado)
        status_font = QFont(option.font)
        status_font.setPixelSize(12)
        status_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(status_font)
        status_w = painter.fontMetrics().horizontalAdvance(status_text) + 12
        status_rect = QRectF(rect.right() - status_w - 10, rect.top(), status_w, rect.height())
        painter.setPen(QColor(status_hex))
        painter.drawText(
            status_rect,
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            status_text,
        )

        # Texto principal (entrada) à esquerda
        text_left = rect.left() + 14
        text_w = max(40.0, status_rect.left() - text_left - 12)

        title_font = QFont(option.font)
        title_font.setPixelSize(13)
        title_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title_font)
        preview = row["preview"] or "—"
        elided_preview = painter.fontMetrics().elidedText(
            preview, Qt.TextElideMode.ElideRight, int(text_w)
        )
        title_rect = QRectF(text_left, rect.top() + 7, text_w, 20)
        painter.setPen(QColor("#f3f6f5"))
        painter.drawText(
            title_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_preview,
        )

        # Linha secundária: data/hora · origem · duração (· ação)
        meta_parts = [_format_short_time(row["created_at"])]
        meta_parts.append(_SOURCE_LABELS.get(row["source"], row["source"]))
        if row["duration_ms"]:
            meta_parts.append(f"{row['duration_ms']} ms")
        if row["actions"] and row["actions"] != "—":
            meta_parts.append(row["actions"])
        meta_text = " · ".join(part for part in meta_parts if part)

        meta_font = QFont(option.font)
        meta_font.setPixelSize(11)
        painter.setFont(meta_font)
        elided_meta = painter.fontMetrics().elidedText(
            meta_text, Qt.TextElideMode.ElideRight, int(text_w)
        )
        meta_rect = QRectF(text_left, rect.top() + 27, text_w, 17)
        painter.setPen(QColor("#8c9c96"))
        painter.drawText(
            meta_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_meta,
        )

        painter.restore()


class _HistoryTableModel(QAbstractTableModel):
    """Modelo virtualizado leve de 1 coluna para renderizar apenas os cartões visíveis."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def append_rows(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        start = len(self._rows)
        self.beginInsertRows(QModelIndex(), start, start + len(rows) - 1)
        self._rows.extend(rows)
        self.endInsertRows()

    def entry_at(self, row: int) -> dict[str, Any] | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return 1

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return row
        if role == Qt.ItemDataRole.DisplayRole:
            return row["preview"]
        return None


class _HistoryTableView(QTableView):
    """Subclasse leve de QTableView que expõe rowCount() para compatibilidade."""

    def rowCount(self) -> int:
        model = self.model()
        return model.rowCount() if model is not None else 0


class HistoryView(QWidget):
    """Lista virtualizada e filtrável do histórico de comandos executados pela Panda."""

    PAGE_SIZE = 50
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

    def __init__(
        self,
        history_repo: HistoryRepo,
        parent: QWidget | None = None,
        *,
        lazy_load: bool = False,
        debounce_ms: int = 250,
    ) -> None:
        super().__init__(parent)
        self._history_repo = history_repo
        self._loaded_count = 0
        self._dirty = True
        self._last_response = ""
        self._debounce_ms = max(0, int(debounce_ms))

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(self._debounce_ms)
        self._search_timer.timeout.connect(self.refresh)

        self._build_ui()

        self._find_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._find_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._find_shortcut.activated.connect(self.search_input.setFocus)

        self._refresh_shortcut = QShortcut(QKeySequence("F5"), self)
        self._refresh_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._refresh_shortcut.activated.connect(self.refresh)

        if not lazy_load:
            self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(12)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(12)
        splitter.setStyleSheet("QSplitter { background: transparent; }")

        # Card principal: filtros + lista limpa de 2 linhas
        list_card = QFrame()
        list_card.setObjectName("CardFrame")
        list_layout = QVBoxLayout(list_card)
        list_layout.setContentsMargins(16, 14, 16, 12)
        list_layout.setSpacing(10)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setMinimumHeight(34)
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("Filtrar histórico... (Ctrl+F)")
        self.search_input.textChanged.connect(self._schedule_search)
        self.search_input.returnPressed.connect(self.refresh)
        filter_row.addWidget(self.search_input, 1)

        self.status_combo = QComboBox()
        self.status_combo.setMinimumHeight(34)
        for label, value in self.STATUS_FILTERS:
            self.status_combo.addItem(label, value)
        self.status_combo.currentIndexChanged.connect(self.refresh)
        filter_row.addWidget(self.status_combo)

        self.count_label = QLabel("")
        self.count_label.setObjectName("MutedLabel")
        self.count_label.setStyleSheet("font-size: 12px; color: #8c9c96; padding: 0 6px; background: transparent;")
        filter_row.addWidget(self.count_label)

        self.refresh_button = QPushButton("Atualizar")
        self.refresh_button.setObjectName("GhostButton")
        self.refresh_button.setMinimumHeight(32)
        self.refresh_button.clicked.connect(self.refresh)
        filter_row.addWidget(self.refresh_button)
        list_layout.addLayout(filter_row)

        self.model = _HistoryTableModel(self)
        self.table = _HistoryTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegate(_HistoryRowDelegate(self.table))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        self.table.setMouseTracking(True)
        self.table.horizontalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(56)
        self.table.setStyleSheet(
            "QTableView { background: transparent; border: none; outline: none; "
            "selection-background-color: transparent; }"
            "QTableView::item { padding: 0px; background: transparent; }"
            "QTableView::item:selected, QTableView::item:selected:active, "
            "QTableView::item:selected:!active { background: transparent; }"
        )
        self.table.viewport().setObjectName("HistoryTableViewport")
        self.table.viewport().setStyleSheet("QWidget#HistoryTableViewport { background: transparent; }")
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        list_layout.addWidget(self.table, 1)

        footer_row = QHBoxLayout()
        footer_row.addStretch(1)
        self.load_more_button = QPushButton("Carregar mais registros")
        self.load_more_button.setObjectName("GhostButton")
        self.load_more_button.clicked.connect(self.load_more)
        self.load_more_button.hide()
        footer_row.addWidget(self.load_more_button)
        footer_row.addStretch(1)
        list_layout.addLayout(footer_row)

        splitter.addWidget(list_card)

        # Card de detalhes estilo Noir Sanctuary
        detail_card = QFrame()
        detail_card.setObjectName("CardFrame")
        detail_layout = QVBoxLayout(detail_card)
        detail_layout.setContentsMargins(18, 14, 18, 14)
        detail_layout.setSpacing(6)

        detail_header = QHBoxLayout()
        detail_header.setSpacing(7)
        bamboo_detail = QLabel()
        bamboo_detail.setPixmap(create_bamboo_accent_pixmap(13))
        bamboo_detail.setFixedSize(13, 13)
        detail_header.addWidget(bamboo_detail)
        detail_caption = QLabel("DETALHES")
        detail_caption.setStyleSheet(
            "font-size: 11px; font-weight: 700; letter-spacing: 0.9px; "
            "color: #70f4b1; background: transparent;"
        )
        detail_header.addWidget(detail_caption)
        detail_header.addStretch(1)

        self.copy_response_button = QPushButton("Copiar resposta")
        self.copy_response_button.setEnabled(False)
        self.copy_response_button.setStyleSheet(
            "QPushButton { background-color: rgba(112, 244, 177, 0.14); color: #b4fad5; "
            "border: 1px solid rgba(112, 244, 177, 0.36); border-radius: 8px; "
            "padding: 4px 12px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background-color: rgba(112, 244, 177, 0.24); }"
            "QPushButton:disabled { color: #5b6964; background: rgba(255,255,255,0.04); "
            "border-color: rgba(255,255,255,0.08); }"
        )
        self.copy_response_button.clicked.connect(self._copy_response)
        detail_header.addWidget(self.copy_response_button)
        detail_layout.addLayout(detail_header)

        self.meta_label = QLabel("")
        self.meta_label.setStyleSheet("font-size: 11px; color: #8c9c96; background: transparent;")
        self.meta_label.hide()
        detail_layout.addWidget(self.meta_label)

        self.detail_text = QTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setMinimumHeight(88)
        self.detail_text.setStyleSheet(
            "QTextEdit { background: transparent; border: none; padding: 2px 0px; "
            "color: #e6eeec; font-size: 13px; }"
        )
        self.detail_text.setPlaceholderText(
            "Selecione um registro para visualizar a resposta completa e metadados."
        )
        detail_layout.addWidget(self.detail_text, 1)

        splitter.addWidget(detail_card)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([380, 155])
        root.addWidget(splitter, 1)

    def _schedule_search(self) -> None:
        if self._debounce_ms == 0:
            self.refresh()
        else:
            self._search_timer.start()

    def mark_dirty(self) -> None:
        self._dirty = True

    def refresh_if_dirty(self) -> None:
        if self._dirty:
            self.refresh()

    def refresh(self) -> None:
        self._search_timer.stop()
        search_term = self.search_input.text().strip() or None
        status_filter = self.status_combo.currentData()
        rows = self._history_repo.list_recent_summaries(
            limit=self.PAGE_SIZE,
            offset=0,
            status=status_filter,
            search=search_term,
        )
        self.model.set_rows(rows)
        self._loaded_count = len(rows)
        self._dirty = False
        self._last_response = ""
        self.copy_response_button.setEnabled(False)
        self.meta_label.hide()
        self.load_more_button.setVisible(len(rows) == self.PAGE_SIZE)
        self._update_count_label()

    def load_more(self) -> None:
        search_term = self.search_input.text().strip() or None
        status_filter = self.status_combo.currentData()
        rows = self._history_repo.list_recent_summaries(
            limit=self.PAGE_SIZE,
            offset=self._loaded_count,
            status=status_filter,
            search=search_term,
        )
        self.model.append_rows(rows)
        self._loaded_count += len(rows)
        self.load_more_button.setVisible(len(rows) == self.PAGE_SIZE)
        self._update_count_label()

    def _update_count_label(self) -> None:
        n = self._loaded_count
        if n == 0:
            self.count_label.setText("0 itens")
        elif n == 1:
            self.count_label.setText("1 item")
        else:
            self.count_label.setText(f"{n} itens")

    def _copy_response(self) -> None:
        if self._last_response:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(self._last_response)

    def _on_selection_changed(self) -> None:
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            return
        row_idx = indexes[0].row()
        summary = self.model.entry_at(row_idx)
        if summary is None:
            return
        entry = self._history_repo.get_by_id(summary["id"])
        if entry is None:
            return

        src_label = _SOURCE_LABELS.get(entry.source, entry.source)
        meta_parts = [f"ID {entry.id}", src_label, f"{entry.duration_ms} ms"]
        if entry.reasoning_metrics:
            first = entry.reasoning_metrics[0]
            mode = "Estendido" if first.get("think") else "Rápido"
            meta_parts.append(f"{first.get('model')} ({mode})")
        self.meta_label.setText(" · ".join(meta_parts))
        self.meta_label.show()

        lines: list[str] = []
        if entry.assistant_response:
            lines.append(entry.assistant_response)
        if entry.transcript is not None and entry.transcript != entry.raw_input:
            lines.append(f"\nTranscrição: {entry.transcript}")
        if entry.error_message:
            lines.append(f"\nErro: {entry.error_message}")

        labels = {
            "chat": "Comandos e conversa",
            "plan": "Planejamento",
            "writing": "Escrita",
            "research": "Pesquisa",
            "vision": "Visão",
        }
        if entry.reasoning_metrics:
            lines.append("")
            for number, metric in enumerate(entry.reasoning_metrics, 1):
                mode = "Estendido" if metric.get("think") else "Rápido"
                task = metric.get("task", "")
                lines.append(
                    f"Chamada {number}/{len(entry.reasoning_metrics)} · {labels.get(task, task)} · "
                    f"{metric.get('model')} · {mode} · {metric.get('reason')} · "
                    f"{metric.get('elapsed_ms')} ms · Tokens de entrada/saída "
                    f"{metric.get('input_tokens') if metric.get('input_tokens') is not None else '—'}/"
                    f"{metric.get('output_tokens') if metric.get('output_tokens') is not None else '—'}"
                )

        self._last_response = entry.assistant_response or ""
        self.copy_response_button.setEnabled(bool(self._last_response))
        self.detail_text.setPlainText("\n".join(lines).strip())


__all__ = ["HistoryView"]
