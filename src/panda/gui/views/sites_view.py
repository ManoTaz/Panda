"""Tela 3: Sites Favoritos e Atalhos Web (CRUD com validação http/https)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from panda.gui.theme import make_icon_button, make_noir_card
from panda.registry.security import validate_http_url
from panda.storage.models import FavoriteSite
from panda.storage.repositories import SitesRepo, normalize_text


class SitesView(QWidget):
    """Gerenciamento CRUD de sites favoritos com validação de URL."""

    def __init__(self, sites_repo: SitesRepo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sites_repo = sites_repo
        self._sites_cache: list[FavoriteSite] = []
        self._selected_site_id: int | None = None
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(12)

        list_card, list_body = make_noir_card(margins=(16, 14, 16, 14), spacing=10)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setMinimumHeight(34)
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("Filtrar sites por nome, URL ou apelido...")
        self.search_input.textChanged.connect(self._render_table)
        search_row.addWidget(self.search_input, 1)

        self.refresh_button = make_icon_button("refresh", "Atualizar lista de sites", size=(34, 34))
        self.refresh_button.clicked.connect(self.refresh)
        search_row.addWidget(self.refresh_button)
        list_body.addLayout(search_row)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Nome", "URL", "Apelidos"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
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
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        list_body.addWidget(self.table, 1)

        root.addWidget(list_card, 1)

        form_card, form_body = make_noir_card("Detalhes do Site")

        form = QFormLayout()
        form.setSpacing(9)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.name_input = QLineEdit()
        self.name_input.setMinimumHeight(32)
        self.name_input.setPlaceholderText("Ex.: GitHub")
        form.addRow("Nome:", self.name_input)

        self.url_input = QLineEdit()
        self.url_input.setMinimumHeight(32)
        self.url_input.setPlaceholderText("Ex.: https://github.com")
        form.addRow("URL:", self.url_input)

        self.aliases_input = QLineEdit()
        self.aliases_input.setMinimumHeight(32)
        self.aliases_input.setPlaceholderText("Separados por vírgula (ex.: git, codigo)")
        form.addRow("Apelidos:", self.aliases_input)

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

        self.save_button = QPushButton("Salvar Site")
        self.save_button.setObjectName("PrimaryButton")
        self.save_button.setMinimumHeight(32)
        self.save_button.clicked.connect(self.save_site)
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
        self._sites_cache = self._sites_repo.list_all()
        self._render_table()

    def _render_table(self) -> None:
        query = normalize_text(self.search_input.text())
        filtered = []
        for site in self._sites_cache:
            if not query:
                filtered.append(site)
                continue
            if (
                query in normalize_text(site.name)
                or query in normalize_text(site.url)
                or any(query in normalize_text(a) for a in site.aliases)
            ):
                filtered.append(site)

        self.table.setRowCount(len(filtered))
        for row_idx, site in enumerate(filtered):
            name_item = QTableWidgetItem(site.name)
            name_item.setData(Qt.ItemDataRole.UserRole, site.id)
            self.table.setItem(row_idx, 0, name_item)
            self.table.setItem(row_idx, 1, QTableWidgetItem(site.url))
            self.table.setItem(row_idx, 2, QTableWidgetItem(", ".join(site.aliases)))

    def _on_selection_changed(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        id_item = self.table.item(row, 0)
        if id_item is None:
            return
        site_id = id_item.data(Qt.ItemDataRole.UserRole)
        site = next((s for s in self._sites_cache if s.id == site_id), None)
        if site is None:
            return

        self._selected_site_id = site.id
        self.name_input.setText(site.name)
        self.url_input.setText(site.url)
        self.aliases_input.setText(", ".join(site.aliases))

    def clear_form(self) -> None:
        self._selected_site_id = None
        self.table.clearSelection()
        self.name_input.clear()
        self.url_input.clear()
        self.aliases_input.clear()
        self.feedback_label.hide()

    def save_site(self) -> bool:
        name = " ".join(self.name_input.text().split()).strip()
        raw_url = self.url_input.text().strip()

        if not name:
            self._set_feedback("Informe o nome do site favorito.", "error")
            return False

        try:
            safe_url = validate_http_url(raw_url)
        except ValueError as exc:
            self._set_feedback(f"URL inválida: {exc}", "error")
            return False

        aliases = [
            part.strip()
            for part in self.aliases_input.text().split(",")
            if part.strip()
        ]
        saved = self._sites_repo.add_or_update(
            FavoriteSite(
                id=self._selected_site_id,
                name=name,
                url=safe_url,
                aliases=aliases,
            )
        )
        self._selected_site_id = saved.id
        self.url_input.setText(saved.url)
        self.refresh()
        self._set_feedback(f"Site '{saved.name}' salvo com sucesso.", "success")
        return True

    def delete_selected(self) -> bool:
        if self._selected_site_id is None:
            self._set_feedback("Selecione um site na tabela para excluir.", "warning")
            return False
        deleted = self._sites_repo.delete(self._selected_site_id)
        if deleted:
            self.clear_form()
            self.refresh()
            self._set_feedback("Site excluído.", "success")
            return True
        self._set_feedback("Site não encontrado para exclusão.", "error")
        return False


__all__ = ["SitesView"]
