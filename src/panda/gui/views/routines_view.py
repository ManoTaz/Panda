"""Tela 4: Editor de Rotinas multi-ação com validação via FunctionRegistry."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from panda.gui.theme import (
    ToggleSwitch,
    add_noir_kv_row,
    make_icon_button,
    make_noir_card,
)
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionNotFoundError, ActionValidationError
from panda.storage.models import Routine, RoutineStep
from panda.storage.repositories import RoutinesRepo


class RoutinesView(QWidget):
    """CRUD completo de rotinas com validação estrita dos passos no FunctionRegistry."""

    def __init__(
        self,
        routines_repo: RoutinesRepo,
        registry: FunctionRegistry,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._routines_repo = routines_repo
        self._registry = registry
        self._routines_cache: list[Routine] = []
        self._selected_routine_id: int | None = None
        self._steps: list[RoutineStep] = []

        self._build_ui()
        self.refresh_actions_catalog()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(12)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(12)
        splitter.setChildrenCollapsible(False)
        splitter.setStyleSheet(
            "QSplitter { background: transparent; }"
            "QSplitter::handle { background: transparent; width: 12px; }"
            "QSplitter::handle:hover { background: rgba(112, 244, 177, 0.20); border-radius: 4px; }"
        )

        # Painel esquerdo: lista de rotinas
        left_panel, left_body = make_noir_card(margins=(16, 14, 16, 14), spacing=10)
        left_header = QHBoxLayout()
        left_title = QLabel("ROTINAS")
        left_title.setStyleSheet(
            "font-size: 11px; font-weight: 700; letter-spacing: 0.9px; "
            "color: #70f4b1; background: transparent;"
        )
        left_header.addWidget(left_title)
        left_header.addStretch(1)
        self.refresh_button = make_icon_button("refresh", "Atualizar rotinas", size=(30, 28))
        self.refresh_button.clicked.connect(self.refresh)
        left_header.addWidget(self.refresh_button)
        left_body.addLayout(left_header)

        table_style = (
            "QTableWidget { background-color: #090d0c; border: 1px solid rgba(255, 255, 255, 0.09); "
            "border-radius: 10px; }"
            "QTableWidget::item { padding: 6px 9px; }"
            "QTableWidget::item:selected { background-color: rgba(112, 244, 177, 0.16); color: #f3f6f5; }"
        )

        self.routines_table = QTableWidget(0, 3)
        self.routines_table.setHorizontalHeaderLabels(["Nome", "Ativa", "Passos"])
        self.routines_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.routines_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.routines_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.routines_table.setAlternatingRowColors(True)
        self.routines_table.setShowGrid(False)
        self.routines_table.verticalHeader().setVisible(False)
        self.routines_table.verticalHeader().setDefaultSectionSize(34)
        self.routines_table.setStyleSheet(table_style)
        self.routines_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.routines_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.routines_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.routines_table.itemSelectionChanged.connect(self._on_routine_selected)
        left_body.addWidget(self.routines_table, 1)

        splitter.addWidget(left_panel)

        # Painel direito: editor de rotina e passos
        right_panel, right_body = make_noir_card("Editor de Rotina", margins=(18, 15, 18, 15), spacing=10)

        form = QFormLayout()
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.name_input = QLineEdit()
        self.name_input.setMinimumHeight(32)
        self.name_input.setPlaceholderText("Ex.: Modo Trabalho")
        form.addRow("Nome:", self.name_input)

        self.description_input = QLineEdit()
        self.description_input.setMinimumHeight(32)
        self.description_input.setPlaceholderText("Descrição opcional da rotina")
        form.addRow("Descrição:", self.description_input)

        self.triggers_input = QLineEdit()
        self.triggers_input.setMinimumHeight(32)
        self.triggers_input.setPlaceholderText("Frases-gatilho separadas por vírgula (ex.: iniciar trabalho)")
        form.addRow("Gatilhos:", self.triggers_input)

        right_body.addLayout(form)

        self.enabled_checkbox = ToggleSwitch("")
        self.enabled_checkbox.setChecked(True)
        add_noir_kv_row(right_body, "Rotina habilitada", self.enabled_checkbox)

        # Tabela de passos ordenados
        steps_caption = QLabel("PASSOS DA ROTINA")
        steps_caption.setStyleSheet(
            "font-size: 11px; font-weight: 700; letter-spacing: 0.7px; "
            "color: #9aa8a3; background: transparent; margin-top: 4px;"
        )
        right_body.addWidget(steps_caption)

        self.steps_table = QTableWidget(0, 3)
        self.steps_table.setHorizontalHeaderLabels(["Ação", "Argumentos (JSON)", "Continuar se falhar"])
        self.steps_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.steps_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.steps_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.steps_table.setAlternatingRowColors(True)
        self.steps_table.setShowGrid(False)
        self.steps_table.verticalHeader().setVisible(False)
        self.steps_table.verticalHeader().setDefaultSectionSize(32)
        self.steps_table.setStyleSheet(table_style)
        self.steps_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.steps_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.steps_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.steps_table.itemSelectionChanged.connect(self._on_step_selected)
        right_body.addWidget(self.steps_table, 1)

        # Construtor de passo
        step_form = QFormLayout()
        step_form.setSpacing(7)
        step_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.action_combo = QComboBox()
        self.action_combo.setMinimumHeight(32)
        self.action_combo.currentIndexChanged.connect(self._on_action_combo_changed)
        step_form.addRow("Ação:", self.action_combo)

        self.action_hint_label = QLabel("")
        self.action_hint_label.setObjectName("MutedLabel")
        self.action_hint_label.setWordWrap(True)
        step_form.addRow("Parâmetros:", self.action_hint_label)

        self.step_args_input = QPlainTextEdit()
        self.step_args_input.setPlainText("{}")
        self.step_args_input.setMaximumHeight(68)
        step_form.addRow("JSON:", self.step_args_input)

        right_body.addLayout(step_form)

        self.continue_on_error_checkbox = ToggleSwitch("")
        add_noir_kv_row(right_body, "Continuar mesmo em caso de erro", self.continue_on_error_checkbox)

        step_btns = QHBoxLayout()
        step_btns.setSpacing(6)
        self.add_step_button = QPushButton("Adicionar")
        self.add_step_button.setMinimumHeight(30)
        self.add_step_button.clicked.connect(self.add_step)
        step_btns.addWidget(self.add_step_button)

        self.update_step_button = QPushButton("Atualizar")
        self.update_step_button.setMinimumHeight(30)
        self.update_step_button.clicked.connect(self.update_selected_step)
        step_btns.addWidget(self.update_step_button)

        self.move_up_button = make_icon_button("arrow_up", "Mover passo para cima", size=(30, 30))
        self.move_up_button.clicked.connect(lambda: self.move_step(-1))
        step_btns.addWidget(self.move_up_button)

        self.move_down_button = make_icon_button("arrow_down", "Mover passo para baixo", size=(30, 30))
        self.move_down_button.clicked.connect(lambda: self.move_step(1))
        step_btns.addWidget(self.move_down_button)

        step_btns.addStretch(1)
        self.remove_step_button = QPushButton("Remover Passo")
        self.remove_step_button.setMinimumHeight(30)
        self.remove_step_button.clicked.connect(self.remove_selected_step)
        step_btns.addWidget(self.remove_step_button)
        right_body.addLayout(step_btns)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.hide()
        right_body.addWidget(self.feedback_label)

        routine_btns = QHBoxLayout()
        routine_btns.setSpacing(8)
        self.new_button = QPushButton("Nova Rotina")
        self.new_button.setMinimumHeight(32)
        self.new_button.clicked.connect(self.clear_form)
        routine_btns.addWidget(self.new_button)
        routine_btns.addStretch(1)

        self.delete_button = QPushButton("Excluir Rotina")
        self.delete_button.setObjectName("DangerButton")
        self.delete_button.setMinimumHeight(32)
        self.delete_button.clicked.connect(self.delete_selected)
        routine_btns.addWidget(self.delete_button)

        self.save_button = QPushButton("Salvar Rotina")
        self.save_button.setObjectName("PrimaryButton")
        self.save_button.setMinimumHeight(32)
        self.save_button.clicked.connect(self.save_routine)
        routine_btns.addWidget(self.save_button)
        right_body.addLayout(routine_btns)

        splitter.addWidget(right_panel)
        splitter.setSizes([280, 560])
        root.addWidget(splitter, 1)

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

    def refresh_actions_catalog(self) -> None:
        current = self.action_combo.currentData()
        self.action_combo.blockSignals(True)
        self.action_combo.clear()
        for spec in sorted(self._registry.list_specs(), key=lambda s: s.name):
            self.action_combo.addItem(f"{spec.name} [{spec.category}]", spec.name)
        if current:
            idx = self.action_combo.findData(current)
            if idx >= 0:
                self.action_combo.setCurrentIndex(idx)
        self.action_combo.blockSignals(False)
        self._on_action_combo_changed()

    def _on_action_combo_changed(self) -> None:
        action_name = self.action_combo.currentData()
        if not action_name:
            self.action_hint_label.setText("")
            return
        try:
            spec = self._registry.get(str(action_name))
        except ActionNotFoundError:
            self.action_hint_label.setText("")
            return

        fields_desc = []
        for field_name, field_info in spec.args_model.model_fields.items():
            req = "obrigatório" if field_info.is_required() else "opcional"
            fields_desc.append(f"{field_name} ({req})")
        hint = spec.description
        if fields_desc:
            hint += f" — Campos: {', '.join(fields_desc)}"
        self.action_hint_label.setText(hint)

    def refresh(self) -> None:
        self._routines_cache = self._routines_repo.list_all()
        self.routines_table.setRowCount(len(self._routines_cache))
        for row_idx, routine in enumerate(self._routines_cache):
            name_item = QTableWidgetItem(routine.name)
            name_item.setData(Qt.ItemDataRole.UserRole, routine.id)
            self.routines_table.setItem(row_idx, 0, name_item)
            self.routines_table.setItem(row_idx, 1, QTableWidgetItem("Sim" if routine.enabled else "Não"))
            self.routines_table.setItem(row_idx, 2, QTableWidgetItem(str(len(routine.steps))))

    def _render_steps(self) -> None:
        self.steps_table.setRowCount(len(self._steps))
        for idx, step in enumerate(self._steps):
            self.steps_table.setItem(idx, 0, QTableWidgetItem(step.action_name))
            self.steps_table.setItem(
                idx,
                1,
                QTableWidgetItem(json.dumps(step.arguments, ensure_ascii=False)),
            )
            self.steps_table.setItem(
                idx,
                2,
                QTableWidgetItem("Sim" if step.continue_on_error else "Não"),
            )

    def _on_routine_selected(self) -> None:
        row = self.routines_table.currentRow()
        if row < 0:
            return
        id_item = self.routines_table.item(row, 0)
        if id_item is None:
            return
        routine_id = id_item.data(Qt.ItemDataRole.UserRole)
        routine = next((r for r in self._routines_cache if r.id == routine_id), None)
        if routine is None:
            return

        self._selected_routine_id = routine.id
        self.name_input.setText(routine.name)
        self.description_input.setText(routine.description)
        self.triggers_input.setText(", ".join(routine.trigger_phrases))
        self.enabled_checkbox.setChecked(routine.enabled)
        self._steps = [step.model_copy(deep=True) for step in routine.steps]
        self._render_steps()

    def _on_step_selected(self) -> None:
        row = self.steps_table.currentRow()
        if row < 0 or row >= len(self._steps):
            return
        step = self._steps[row]
        idx = self.action_combo.findData(step.action_name)
        if idx >= 0:
            self.action_combo.setCurrentIndex(idx)
        self.step_args_input.setPlainText(
            json.dumps(step.arguments, ensure_ascii=False, indent=2)
        )
        self.continue_on_error_checkbox.setChecked(step.continue_on_error)

    def _parse_and_validate_step_inputs(self) -> RoutineStep | None:
        action_name = self.action_combo.currentData()
        if not action_name:
            self._set_feedback("Selecione uma ação registrada para o passo.", "error")
            return None

        raw_json = self.step_args_input.toPlainText().strip() or "{}"
        try:
            parsed: Any = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            self._set_feedback(f"JSON de argumentos inválido: {exc}", "error")
            return None

        if not isinstance(parsed, dict):
            self._set_feedback("Os argumentos do passo devem ser um objeto JSON ({...}).", "error")
            return None

        try:
            self._registry.validate_call(str(action_name), parsed)
        except (ActionNotFoundError, ActionValidationError) as exc:
            self._set_feedback(f"Passo inválido: {exc}", "error")
            return None

        return RoutineStep(
            action_name=str(action_name),
            arguments=parsed,
            continue_on_error=self.continue_on_error_checkbox.isChecked(),
        )

    def add_step(self) -> bool:
        step = self._parse_and_validate_step_inputs()
        if step is None:
            return False
        self._steps.append(step)
        self._render_steps()
        self.steps_table.selectRow(len(self._steps) - 1)
        self._set_feedback(f"Passo '{step.action_name}' adicionado.", "success")
        return True

    def update_selected_step(self) -> bool:
        row = self.steps_table.currentRow()
        if row < 0 or row >= len(self._steps):
            self._set_feedback("Selecione um passo na tabela para atualizar.", "warning")
            return False
        step = self._parse_and_validate_step_inputs()
        if step is None:
            return False
        self._steps[row] = step
        self._render_steps()
        self.steps_table.selectRow(row)
        self._set_feedback(f"Passo {row + 1} atualizado.", "success")
        return True

    def move_step(self, delta: int) -> None:
        row = self.steps_table.currentRow()
        target = row + delta
        if row < 0 or row >= len(self._steps) or target < 0 or target >= len(self._steps):
            return
        self._steps[row], self._steps[target] = self._steps[target], self._steps[row]
        self._render_steps()
        self.steps_table.selectRow(target)

    def remove_selected_step(self) -> None:
        row = self.steps_table.currentRow()
        if row < 0 or row >= len(self._steps):
            return
        self._steps.pop(row)
        self._render_steps()

    def clear_form(self) -> None:
        self._selected_routine_id = None
        self.routines_table.clearSelection()
        self.name_input.clear()
        self.description_input.clear()
        self.triggers_input.clear()
        self.enabled_checkbox.setChecked(True)
        self._steps = []
        self._render_steps()
        self.step_args_input.setPlainText("{}")
        self.continue_on_error_checkbox.setChecked(False)
        self.feedback_label.hide()

    def save_routine(self) -> bool:
        name = " ".join(self.name_input.text().split()).strip()
        if not name:
            self._set_feedback("Informe o nome da rotina.", "error")
            return False

        if not self._steps:
            self._set_feedback("Adicione pelo menos um passo válido à rotina.", "error")
            return False

        for idx, step in enumerate(self._steps, start=1):
            try:
                self._registry.validate_call(step.action_name, step.arguments)
            except (ActionNotFoundError, ActionValidationError) as exc:
                self._set_feedback(f"Erro de validação no passo {idx}: {exc}", "error")
                return False

        triggers = [
            part.strip()
            for part in self.triggers_input.text().split(",")
            if part.strip()
        ]
        saved = self._routines_repo.add_or_update(
            Routine(
                id=self._selected_routine_id,
                name=name,
                description=self.description_input.text().strip(),
                trigger_phrases=triggers,
                steps=list(self._steps),
                enabled=self.enabled_checkbox.isChecked(),
            )
        )
        self._selected_routine_id = saved.id
        self.refresh()
        self._set_feedback(f"Rotina '{saved.name}' salva com sucesso.", "success")
        return True

    def delete_selected(self) -> bool:
        if self._selected_routine_id is None:
            self._set_feedback("Selecione uma rotina para excluir.", "warning")
            return False
        deleted = self._routines_repo.delete(self._selected_routine_id)
        if deleted:
            self.clear_form()
            self.refresh()
            self._set_feedback("Rotina excluída.", "success")
            return True
        self._set_feedback("Rotina não encontrada para exclusão.", "error")
        return False


__all__ = ["RoutinesView"]
