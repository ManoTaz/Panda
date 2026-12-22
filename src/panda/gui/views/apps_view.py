"""Tela 2: Aplicativos Cadastrados (CRUD + detecção em thread separada)."""

from __future__ import annotations

import logging
import shlex

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from panda.gui.theme import make_icon_button, make_noir_card
from panda.registry.security import is_blocked_shell_interpreter
from panda.services.app_discovery import AppDiscoveryService
from panda.storage.models import RegisteredApp
from panda.storage.repositories import AppsRepo, normalize_text

logger = logging.getLogger("panda.gui.views.apps")


class _AppDiscoveryWorker(QObject):
    finished_sync = Signal(int)
    failed = Signal(str)

    def __init__(self, apps_repo: AppsRepo) -> None:
        super().__init__()
        self._apps_repo = apps_repo

    @Slot()
    def run(self) -> None:
        try:
            service = AppDiscoveryService()
            synced = service.sync_to_repo(self._apps_repo)
            self.finished_sync.emit(len(synced))
        except Exception as exc:
            logger.exception("Erro ao detectar aplicativos instalados")
            self.failed.emit(str(exc))


class AppsView(QWidget):
    """Gerenciamento de aplicativos cadastrados e descoberta automática do Windows."""

    def __init__(self, apps_repo: AppsRepo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._apps_repo = apps_repo
        self._apps_cache: list[RegisteredApp] = []
        self._selected_app_id: int | None = None
        self._scan_thread: QThread | None = None
        self._scan_worker: _AppDiscoveryWorker | None = None

        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(12)

        # Card principal: busca + ações + tabela limpa
        list_card, list_body = make_noir_card(margins=(16, 14, 16, 14), spacing=10)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setMinimumHeight(34)
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("Filtrar aplicativos por nome, apelido ou executável...")
        self.search_input.textChanged.connect(self._render_table)
        search_row.addWidget(self.search_input, 1)

        self.refresh_button = make_icon_button("refresh", "Atualizar lista de aplicativos", size=(34, 34))
        self.refresh_button.clicked.connect(self.refresh)
        search_row.addWidget(self.refresh_button)

        self.discover_button = QPushButton("Detectar instalados")
        self.discover_button.setObjectName("PrimaryButton")
        self.discover_button.setMinimumHeight(34)
        self.discover_button.clicked.connect(self.start_discovery)
        search_row.addWidget(self.discover_button)
        list_body.addLayout(search_row)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["Nome", "Executável", "Apelidos", "Argumentos", "Origem"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setStyleSheet(
            "QTableWidget { background-color: #090d0c; border: 1px solid rgba(255, 255, 255, 0.09); "
            "border-radius: 10px; }"
            "QTableWidget::item { padding: 6px 9px; }"
            "QTableWidget::item:selected { background-color: rgba(112, 244, 177, 0.16); color: #f3f6f5; }"
        )
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self._delete_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.table)
        self._delete_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._delete_shortcut.activated.connect(self.delete_selected)
        list_body.addWidget(self.table, 1)

        root.addWidget(list_card, 1)

        # Formulário CRUD em card escuro com folha de bambu
        form_card, form_body = make_noir_card("Detalhes do Aplicativo")

        form = QFormLayout()
        form.setSpacing(9)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.name_input = QLineEdit()
        self.name_input.setMinimumHeight(32)
        self.name_input.setPlaceholderText("Ex.: Spotify")
        form.addRow("Nome:", self.name_input)

        exe_row = QHBoxLayout()
        exe_row.setSpacing(8)
        self.exe_input = QLineEdit()
        self.exe_input.setMinimumHeight(32)
        self.exe_input.setPlaceholderText(r"Ex.: C:\Users\...\Spotify.exe")
        exe_row.addWidget(self.exe_input, 1)
        self.browse_button = make_icon_button("folder", "Procurar executável...", size=(34, 32))
        self.browse_button.clicked.connect(self._browse_executable)
        exe_row.addWidget(self.browse_button)
        form.addRow("Executável:", exe_row)

        self.aliases_input = QLineEdit()
        self.aliases_input.setMinimumHeight(32)
        self.aliases_input.setPlaceholderText("Separados por vírgula (ex.: musica, player)")
        form.addRow("Apelidos:", self.aliases_input)

        self.args_input = QLineEdit()
        self.args_input.setMinimumHeight(32)
        self.args_input.setPlaceholderText("Argumentos opcionais (ex.: --minimized)")
        form.addRow("Argumentos:", self.args_input)

        form_body.addLayout(form)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.hide()
        form_body.addWidget(self.feedback_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.new_button = QPushButton("Novo")
        self.new_button.setMinimumHeight(32)
        self.new_button.clicked.connect(self.clear_form)
        btn_row.addWidget(self.new_button)

        btn_row.addStretch(1)

        self.delete_button = QPushButton("Excluir")
        self.delete_button.setObjectName("DangerButton")
        self.delete_button.setMinimumHeight(32)
        self.delete_button.clicked.connect(self.delete_selected)
        btn_row.addWidget(self.delete_button)

        self.save_button = QPushButton("Salvar Aplicativo")
        self.save_button.setObjectName("PrimaryButton")
        self.save_button.setMinimumHeight(32)
        self.save_button.clicked.connect(self.save_app)
        btn_row.addWidget(self.save_button)
        form_body.addLayout(btn_row)

        root.addWidget(form_card)

    def _set_feedback(self, text: str, kind: str = "success") -> None:
        obj_name = {
            "success": "FeedbackSuccess",
            "error": "FeedbackError",
            "warning": "FeedbackWarning",
        }.get(kind, "FeedbackSuccess")
        self.feedback_label.setObjectName(obj_name)
        self.feedback_label.style().unpolish(self.feedback_label)
        self.feedback_label.style().polish(self.feedback_label)
        self.feedback_label.setText(text)
        self.feedback_label.show()

    def refresh(self) -> None:
        self._apps_cache = self._apps_repo.list_all()
        self._render_table()

    def _render_table(self) -> None:
        query = normalize_text(self.search_input.text())
        filtered = []
        for app in self._apps_cache:
            if not query:
                filtered.append(app)
                continue
            if (
                query in normalize_text(app.name)
                or query in normalize_text(app.executable_path)
                or any(query in normalize_text(a) for a in app.aliases)
            ):
                filtered.append(app)

        self.table.setRowCount(len(filtered))
        for row_idx, app in enumerate(filtered):
            name_item = QTableWidgetItem(app.name)
            name_item.setData(Qt.ItemDataRole.UserRole, app.id)
            self.table.setItem(row_idx, 0, name_item)
            self.table.setItem(row_idx, 1, QTableWidgetItem(app.executable_path))
            self.table.setItem(row_idx, 2, QTableWidgetItem(", ".join(app.aliases)))
            self.table.setItem(row_idx, 3, QTableWidgetItem(" ".join(app.launch_args)))
            source_label = "Descoberto" if app.source == "discovered" else "Manual"
            self.table.setItem(row_idx, 4, QTableWidgetItem(source_label))

    def _on_selection_changed(self) -> None:
        selected = self.table.selectedItems()
        if not selected:
            return
        row = self.table.currentRow()
        if row < 0:
            return
        id_item = self.table.item(row, 0)
        if id_item is None:
            return
        app_id = id_item.data(Qt.ItemDataRole.UserRole)
        app = next((item for item in self._apps_cache if item.id == app_id), None)
        if app is None:
            return

        self._selected_app_id = app.id
        self.name_input.setText(app.name)
        self.exe_input.setText(app.executable_path)
        self.aliases_input.setText(", ".join(app.aliases))
        self.args_input.setText(" ".join(app.launch_args))

    def clear_form(self) -> None:
        self._selected_app_id = None
        self.table.clearSelection()
        self.name_input.clear()
        self.exe_input.clear()
        self.aliases_input.clear()
        self.args_input.clear()
        self.feedback_label.hide()

    def _browse_executable(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Executável",
            "",
            "Executáveis e Atalhos (*.exe *.lnk);;Todos os Arquivos (*.*)",
        )
        if path:
            self.exe_input.setText(path)

    def save_app(self) -> bool:
        name = " ".join(self.name_input.text().split()).strip()
        exe_path = self.exe_input.text().strip()

        if not name:
            self._set_feedback("Informe o nome do aplicativo.", "error")
            return False
        if not exe_path:
            self._set_feedback("Informe o caminho do executável.", "error")
            return False
        if is_blocked_shell_interpreter(name) or is_blocked_shell_interpreter(exe_path):
            self._set_feedback(
                "Por segurança, interpretadores de shell/script não podem ser cadastrados.",
                "error",
            )
            return False

        aliases = [
            part.strip()
            for part in self.aliases_input.text().split(",")
            if part.strip()
        ]
        raw_args = self.args_input.text().strip()
        try:
            launch_args = shlex.split(raw_args, posix=False) if raw_args else []
        except ValueError:
            launch_args = [part for part in raw_args.split() if part]

        saved = self._apps_repo.add_or_update(
            RegisteredApp(
                id=self._selected_app_id,
                name=name,
                executable_path=exe_path,
                aliases=aliases,
                launch_args=launch_args,
                source="manual",
            )
        )
        self._selected_app_id = saved.id
        self.refresh()
        self._set_feedback(f"Aplicativo '{saved.name}' salvo com sucesso.", "success")
        return True

    def _selected_app_ids(self) -> list[int]:
        ids: list[int] = []
        seen: set[int] = set()
        sel_model = self.table.selectionModel()
        if sel_model is not None:
            for index in sel_model.selectedRows():
                item = self.table.item(index.row(), 0)
                if item is None:
                    continue
                raw_id = item.data(Qt.ItemDataRole.UserRole)
                if raw_id is not None:
                    app_id = int(raw_id)
                    if app_id not in seen:
                        seen.add(app_id)
                        ids.append(app_id)
        if not ids and self._selected_app_id is not None:
            ids.append(int(self._selected_app_id))
        return ids

    def delete_selected(self) -> bool:
        app_ids = self._selected_app_ids()
        if not app_ids:
            self._set_feedback("Selecione um ou mais aplicativos na tabela para excluir.", "warning")
            return False

        count = len(app_ids)
        prompt = (
            "Excluir 1 aplicativo selecionado?"
            if count == 1
            else f"Excluir {count} aplicativos selecionados?"
        )
        reply = QMessageBox.question(
            self,
            "Confirmar exclusão",
            prompt,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False

        deleted_count = 0
        for app_id in app_ids:
            if self._apps_repo.delete(app_id):
                deleted_count += 1

        if deleted_count > 0:
            self.clear_form()
            self.refresh()
            msg = (
                "Aplicativo excluído."
                if deleted_count == 1
                else f"{deleted_count} aplicativos excluídos."
            )
            self._set_feedback(msg, "success")
            return True
        self._set_feedback("Nenhum aplicativo encontrado para exclusão.", "error")
        return False

    def start_discovery(self) -> None:
        if self._scan_thread is not None and self._scan_thread.isRunning():
            return

        self.discover_button.setEnabled(False)
        self.discover_button.setText("Detectando...")
        self._set_feedback("Escaneando Registro e Menu Iniciar em segundo plano...", "warning")

        thread = QThread()
        worker = _AppDiscoveryWorker(self._apps_repo)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.finished_sync.connect(self._on_discovery_finished)
        worker.failed.connect(self._on_discovery_failed)
        worker.finished_sync.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_scan_thread_finished)

        self._scan_thread = thread
        self._scan_worker = worker
        thread.start()

    @Slot(int)
    def _on_discovery_finished(self, count: int) -> None:
        self.refresh()
        self._set_feedback(
            f"Descoberta concluída: {count} aplicativo(s) sincronizado(s).",
            "success",
        )

    @Slot(str)
    def _on_discovery_failed(self, error_msg: str) -> None:
        self._set_feedback(f"Falha ao detectar aplicativos: {error_msg}", "error")

    @Slot()
    def _on_scan_thread_finished(self) -> None:
        self.discover_button.setEnabled(True)
        self.discover_button.setText("Detectar Aplicativos Instalados")
        if self._scan_thread is not None:
            self._scan_thread.deleteLater()
        self._scan_thread = None
        self._scan_worker = None

    def shutdown(self) -> None:
        if self._scan_thread is not None and self._scan_thread.isRunning():
            self._scan_thread.quit()
            self._scan_thread.wait(3000)


__all__ = ["AppsView"]
