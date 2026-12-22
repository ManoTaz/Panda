"""Tela 'Conhecimento': Pastas Autorizadas, Base de Conhecimento FTS5 e Memória de Longo Prazo."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from panda.core.orchestrator import PandaOrchestrator
from panda.gui.theme import (
    ToggleSwitch,
    add_noir_kv_row,
    configure_transparent_scroll_area,
    make_icon_button,
    make_noir_card,
)
from panda.services.knowledge_base import KnowledgeBaseIndex, KnowledgeSyncStats
from panda.storage.models import MemoryEntry
from panda.storage.repositories import MemoriesRepo, SettingsRepo

logger = logging.getLogger("panda.gui.views.knowledge")

MAX_AUTHORIZED_FOLDERS = 16


class _ReindexWorker(QObject):
    finished_sync = Signal(object)
    failed = Signal(str)

    def __init__(self, db_path: Path, roots: list[Path]) -> None:
        super().__init__()
        self._db_path = db_path
        self._roots = list(roots)

    @Slot()
    def run(self) -> None:
        try:
            kb = KnowledgeBaseIndex(self._db_path)
            stats = kb.sync(self._roots)
            self.finished_sync.emit(stats)
        except Exception as exc:
            logger.exception("Falha ao reindexar base de conhecimento")
            self.failed.emit(str(exc))


class _MemoryDialog(QDialog):
    """Diálogo simples para criar ou editar uma memória de longo prazo."""

    def __init__(self, entry: MemoryEntry | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Editar Memória" if entry is not None else "Nova Memória")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.category_combo = QComboBox()
        self.category_combo.addItems(["preferencia", "projeto", "fato", "outro"])
        if entry is not None:
            idx = self.category_combo.findText(entry.category)
            if idx >= 0:
                self.category_combo.setCurrentIndex(idx)
        form.addRow("Categoria:", self.category_combo)

        self.title_input = QLineEdit(entry.title if entry is not None else "")
        self.title_input.setPlaceholderText("Título curto (opcional)")
        form.addRow("Título:", self.title_input)

        self.content_edit = QPlainTextEdit(entry.content if entry is not None else "")
        self.content_edit.setMinimumHeight(100)
        form.addRow("Conteúdo:", self.content_edit)

        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def build_entry(self, existing_id: int | None = None) -> MemoryEntry | None:
        content = self.content_edit.toPlainText().strip()
        if not content:
            return None
        return MemoryEntry(
            id=existing_id,
            category=self.category_combo.currentText(),  # type: ignore[arg-type]
            title=self.title_input.text().strip(),
            content=content,
        )


class KnowledgeView(QWidget):
    """Reúne Pastas Autorizadas, Base de Conhecimento Local e Memória de Longo Prazo."""

    def __init__(
        self,
        settings_repo: SettingsRepo,
        memories_repo: MemoriesRepo,
        orchestrator: PandaOrchestrator,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings_repo = settings_repo
        self._memories_repo = memories_repo
        self._orchestrator = orchestrator
        self._memories_cache: list[MemoryEntry] = []
        self._reindex_thread: QThread | None = None
        self._reindex_worker: _ReindexWorker | None = None

        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget()
        configure_transparent_scroll_area(scroll, container, "Knowledge")

        layout = QVBoxLayout(container)
        layout.setContentsMargins(22, 16, 22, 16)
        layout.setSpacing(14)

        list_style = (
            "QListWidget { background-color: #090d0c; border: 1px solid rgba(255, 255, 255, 0.10); "
            "border-radius: 10px; padding: 4px; }"
            "QListWidget::item { padding: 6px 9px; border-radius: 6px; }"
            "QListWidget::item:selected { background-color: rgba(112, 244, 177, 0.16); color: #f3f6f5; }"
        )

        # 1. Pastas Autorizadas
        folders_card, folders_body = make_noir_card("Pastas Autorizadas")

        self.folders_list = QListWidget()
        self.folders_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.folders_list.setMinimumHeight(104)
        self.folders_list.setStyleSheet(list_style)
        folders_body.addWidget(self.folders_list)

        folders_btns = QHBoxLayout()
        folders_btns.setSpacing(8)
        self.add_folder_button = make_icon_button("folder", "Adicionar pasta autorizada...", color="#70f4b1", size=(34, 32))
        self.add_folder_button.clicked.connect(self._on_add_folder_clicked)
        folders_btns.addWidget(self.add_folder_button)

        self.remove_folders_button = QPushButton("Remover selecionadas")
        self.remove_folders_button.setMinimumHeight(32)
        self.remove_folders_button.clicked.connect(self.remove_selected_folders)
        folders_btns.addWidget(self.remove_folders_button)
        folders_btns.addStretch(1)

        self.folders_count_label = QLabel("0 / 16 pastas")
        self.folders_count_label.setObjectName("MutedLabel")
        folders_btns.addWidget(self.folders_count_label)
        folders_body.addLayout(folders_btns)
        layout.addWidget(folders_card)

        # 2. Base de Conhecimento Local
        kb_card, kb_body = make_noir_card("Base de Conhecimento Local (SQLite FTS5)")

        self.kb_enabled_checkbox = ToggleSwitch("")
        self.kb_enabled_checkbox.toggled.connect(self._on_kb_toggled)
        add_noir_kv_row(kb_body, "Ativar Base de Conhecimento local", self.kb_enabled_checkbox)

        kb_row = QHBoxLayout()
        kb_row.setSpacing(10)
        self.reindex_button = QPushButton("Reindexar agora")
        self.reindex_button.setMinimumHeight(32)
        self.reindex_button.clicked.connect(self.start_reindex)
        kb_row.addWidget(self.reindex_button)

        self.kb_status_label = QLabel("0 arquivos indexados")
        self.kb_status_label.setObjectName("MutedLabel")
        kb_row.addWidget(self.kb_status_label, 1)
        kb_body.addLayout(kb_row)
        layout.addWidget(kb_card)

        # 3. Memória de Longo Prazo
        mem_card, mem_body = make_noir_card("Memória de Longo Prazo (Cofre)")

        self.mem_search_input = QLineEdit()
        self.mem_search_input.setMinimumHeight(34)
        self.mem_search_input.setClearButtonEnabled(True)
        self.mem_search_input.setPlaceholderText("Buscar memórias por título, conteúdo ou categoria...")
        self.mem_search_input.textChanged.connect(self.refresh_memories)
        mem_body.addWidget(self.mem_search_input)

        self.memories_table = QTableWidget(0, 4)
        self.memories_table.setHorizontalHeaderLabels(["ID", "Categoria", "Título", "Conteúdo"])
        self.memories_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.memories_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.memories_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.memories_table.setAlternatingRowColors(True)
        self.memories_table.setShowGrid(False)
        self.memories_table.verticalHeader().setVisible(False)
        self.memories_table.verticalHeader().setDefaultSectionSize(34)
        self.memories_table.setStyleSheet(
            "QTableWidget { background-color: #090d0c; border: 1px solid rgba(255, 255, 255, 0.09); "
            "border-radius: 10px; }"
            "QTableWidget::item { padding: 6px 9px; }"
            "QTableWidget::item:selected { background-color: rgba(112, 244, 177, 0.16); color: #f3f6f5; }"
        )
        self.memories_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.memories_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.memories_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.memories_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.memories_table.setMinimumHeight(180)
        mem_body.addWidget(self.memories_table)

        mem_btns = QHBoxLayout()
        mem_btns.setSpacing(8)
        self.new_memory_button = QPushButton("Nova memória")
        self.new_memory_button.setObjectName("PrimaryButton")
        self.new_memory_button.setMinimumHeight(32)
        self.new_memory_button.clicked.connect(self._on_new_memory_clicked)
        mem_btns.addWidget(self.new_memory_button)

        self.edit_memory_button = make_icon_button("edit", "Editar memória selecionada", size=(34, 32))
        self.edit_memory_button.clicked.connect(self._on_edit_memory_clicked)
        mem_btns.addWidget(self.edit_memory_button)

        mem_btns.addStretch(1)
        self.delete_memories_button = QPushButton("Excluir selecionadas")
        self.delete_memories_button.setObjectName("DangerButton")
        self.delete_memories_button.setMinimumHeight(32)
        self.delete_memories_button.clicked.connect(self.delete_selected_memories)
        mem_btns.addWidget(self.delete_memories_button)
        mem_body.addLayout(mem_btns)
        layout.addWidget(mem_card, 1)

        scroll.setWidget(container)
        outer.addWidget(scroll, 1)

    def _authorized_roots(self) -> list[Path]:
        roots = [Path(p) for p in self._orchestrator.config.conversation_roots]
        data_dir = getattr(self._orchestrator.config, "data_dir", None)
        if data_dir is not None:
            roots.append(Path(data_dir) / "Documentos")
        return roots

    def refresh(self) -> None:
        cfg = self._orchestrator.config
        self.folders_list.clear()
        for root in cfg.conversation_roots:
            self.folders_list.addItem(str(root))
        self.folders_count_label.setText(f"{len(cfg.conversation_roots)} / {MAX_AUTHORIZED_FOLDERS} pastas")

        self.kb_enabled_checkbox.blockSignals(True)
        self.kb_enabled_checkbox.setChecked(bool(cfg.knowledge_base_enabled))
        self.kb_enabled_checkbox.blockSignals(False)
        self._refresh_kb_count()
        self.refresh_memories()

    def _refresh_kb_count(self) -> None:
        db_path = Path(self._orchestrator.config.data_dir) / "knowledge_index.db"
        if not db_path.exists():
            self.kb_status_label.setText("0 arquivos indexados")
            return
        try:
            kb = KnowledgeBaseIndex(db_path)
            with kb._connect() as conn:
                count = int(conn.execute("SELECT COUNT(*) FROM kb_files").fetchone()[0])
            label = "1 arquivo indexado" if count == 1 else f"{count} arquivos indexados"
            self.kb_status_label.setText(label)
        except Exception:
            self.kb_status_label.setText("Índice indisponível")

    def add_folder(self, folder_path: str) -> bool:
        cleaned = (folder_path or "").strip()
        if not cleaned:
            return False
        current = [str(p) for p in self._orchestrator.config.conversation_roots]
        if len(current) >= MAX_AUTHORIZED_FOLDERS:
            return False
        norm_new = str(Path(cleaned).expanduser()).casefold()
        if any(str(Path(p)).casefold() == norm_new for p in current):
            return False
        current.append(cleaned)
        self._settings_repo.set("conversation_roots", current)
        self._orchestrator.reload_settings()
        self.refresh()
        return True

    def _on_add_folder_clicked(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Selecionar pasta autorizada", str(Path.home()))
        if chosen:
            self.add_folder(chosen)

    def remove_selected_folders(self) -> int:
        selected = {item.text().casefold() for item in self.folders_list.selectedItems()}
        if not selected:
            return 0
        current = [str(p) for p in self._orchestrator.config.conversation_roots]
        remaining = [p for p in current if p.casefold() not in selected]
        removed = len(current) - len(remaining)
        if removed > 0:
            self._settings_repo.set("conversation_roots", remaining)
            self._orchestrator.reload_settings()
            self.refresh()
        return removed

    def _on_kb_toggled(self, enabled: bool) -> None:
        self._settings_repo.set("knowledge_base_enabled", bool(enabled))
        self._orchestrator.reload_settings()

    def start_reindex(self) -> None:
        if self._reindex_thread is not None and self._reindex_thread.isRunning():
            return
        db_path = Path(self._orchestrator.config.data_dir) / "knowledge_index.db"
        self.reindex_button.setEnabled(False)
        self.kb_status_label.setText("Reindexando...")

        thread = QThread()
        worker = _ReindexWorker(db_path, self._authorized_roots())
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished_sync.connect(self._on_reindex_finished)
        worker.failed.connect(self._on_reindex_failed)
        worker.finished_sync.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_reindex_thread_finished)
        self._reindex_thread = thread
        self._reindex_worker = worker
        thread.start()

    @Slot(object)
    def _on_reindex_finished(self, stats: KnowledgeSyncStats) -> None:
        self._refresh_kb_count()
        self.kb_status_label.setText(
            f"{self.kb_status_label.text()} (+{stats.indexed}, -{stats.removed})"
        )

    @Slot(str)
    def _on_reindex_failed(self, err: str) -> None:
        self.kb_status_label.setText(f"Erro ao reindexar: {err}")

    @Slot()
    def _on_reindex_thread_finished(self) -> None:
        self.reindex_button.setEnabled(True)
        if self._reindex_thread is not None:
            self._reindex_thread.deleteLater()
        self._reindex_thread = None
        self._reindex_worker = None

    def refresh_memories(self) -> None:
        query = self.mem_search_input.text().strip()
        items = self._memories_repo.search(query) if query else self._memories_repo.list_all()
        self._memories_cache = items
        self.memories_table.setRowCount(len(items))
        for row_idx, mem in enumerate(items):
            id_item = QTableWidgetItem(str(mem.id or ""))
            id_item.setData(Qt.ItemDataRole.UserRole, mem.id)
            self.memories_table.setItem(row_idx, 0, id_item)
            self.memories_table.setItem(row_idx, 1, QTableWidgetItem(mem.category))
            self.memories_table.setItem(row_idx, 2, QTableWidgetItem(mem.title))
            self.memories_table.setItem(row_idx, 3, QTableWidgetItem(mem.content))

    def _selected_memory_ids(self) -> list[int]:
        ids: list[int] = []
        sel_model = self.memories_table.selectionModel()
        if sel_model is None:
            return ids
        for index in sel_model.selectedRows():
            item = self.memories_table.item(index.row(), 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) is not None:
                ids.append(int(item.data(Qt.ItemDataRole.UserRole)))
        return ids

    def _on_new_memory_clicked(self) -> None:
        dlg = _MemoryDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            entry = dlg.build_entry()
            if entry is not None:
                self._memories_repo.add(entry)
                self.refresh_memories()

    def _on_edit_memory_clicked(self) -> None:
        ids = self._selected_memory_ids()
        if not ids:
            return
        mem = next((m for m in self._memories_cache if m.id == ids[0]), None)
        if mem is None:
            return
        dlg = _MemoryDialog(entry=mem, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            updated = dlg.build_entry(existing_id=mem.id)
            if updated is not None:
                self._memories_repo.update(updated)
                self.refresh_memories()

    def delete_selected_memories(self) -> int:
        ids = self._selected_memory_ids()
        if not ids:
            return 0
        count = len(ids)
        prompt = "Excluir 1 memória selecionada?" if count == 1 else f"Excluir {count} memórias selecionadas?"
        reply = QMessageBox.question(
            self,
            "Confirmar exclusão",
            prompt,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return 0
        deleted = self._memories_repo.delete_many(ids)
        self.refresh_memories()
        return deleted

    def shutdown(self) -> None:
        if self._reindex_thread is not None and self._reindex_thread.isRunning():
            self._reindex_thread.quit()
            self._reindex_thread.wait(3000)


__all__ = ["KnowledgeView"]
