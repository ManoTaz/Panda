"""Widget compacto de acompanhamento de tarefas multi-etapas (Etapa 2.9)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from panda.core.task_runner import TaskPlan


class TaskProgressWidget(QFrame):
    """Exibe progresso operacional objetivo (sem raciocínio interno do modelo)."""

    pause_requested = Signal()
    resume_requested = Signal()
    emergency_stop_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CardFrame")
        self._build_ui()
        self.hide()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        header = QHBoxLayout()
        self.title_label = QLabel("Tarefa em andamento")
        self.title_label.setStyleSheet("font-weight: 700; color: #58a6ff; background: transparent;")
        header.addWidget(self.title_label)
        header.addStretch(1)
        self.status_label = QLabel("")
        self.status_label.setStyleSheet("font-weight: 600; color: #2de2d6; background: transparent;")
        header.addWidget(self.status_label)
        layout.addLayout(header)

        self.goal_label = QLabel("")
        self.goal_label.setTextFormat(Qt.PlainText)
        self.goal_label.setWordWrap(True)
        layout.addWidget(self.goal_label)

        self.target_label = QLabel("")
        self.target_label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.target_label)

        self.current_step_label = QLabel("")
        self.current_step_label.setTextFormat(Qt.PlainText)
        self.current_step_label.setWordWrap(True)
        layout.addWidget(self.current_step_label)

        self.completed_label = QLabel("")
        self.completed_label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.completed_label)

        self.next_step_label = QLabel("")
        self.next_step_label.setTextFormat(Qt.PlainText)
        self.next_step_label.setWordWrap(True)
        layout.addWidget(self.next_step_label)

        self.pending_label = QLabel("")
        self.pending_label.setTextFormat(Qt.PlainText)
        self.pending_label.setWordWrap(True)
        layout.addWidget(self.pending_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.pause_button = QPushButton("Pausar")
        self.pause_button.clicked.connect(self.pause_requested.emit)
        btn_row.addWidget(self.pause_button)

        self.resume_button = QPushButton("Continuar")
        self.resume_button.clicked.connect(self.resume_requested.emit)
        btn_row.addWidget(self.resume_button)

        self.emergency_button = QPushButton("Cancelar (Emergência)")
        self.emergency_button.setObjectName("DangerButton")
        self.emergency_button.clicked.connect(self.emergency_stop_requested.emit)
        btn_row.addWidget(self.emergency_button)
        layout.addLayout(btn_row)

    def update_from_plan(self, plan: TaskPlan | None) -> None:
        if plan is None:
            self.hide()
            return

        total = len(plan.steps)
        completed = min(plan.current_index, total)
        current = plan.steps[plan.current_index] if 0 <= plan.current_index < total else None
        nxt = plan.steps[plan.current_index + 1] if 0 <= plan.current_index + 1 < total else None
        target = str(plan.shared_data.get("target_app") or (plan.authorized_apps[0] if plan.authorized_apps else "—"))
        verif = current.status.value if current is not None else "waiting"

        self.goal_label.setText(f"Objetivo: {plan.goal}")
        self.target_label.setText(f"Aplicativo alvo: {target}")
        self.status_label.setText(f"{plan.status.value} • {verif}")
        self.current_step_label.setText(
            f"Etapa atual: {current.description}" if current is not None else "Etapa atual: concluindo"
        )
        self.completed_label.setText(f"Concluídas: {completed}/{total}")
        self.next_step_label.setText(
            f"Próxima ação: {nxt.description}" if nxt is not None else "Próxima ação: finalizar tarefa"
        )
        if plan.pending_info:
            self.pending_label.setText(f"Pendências: {'; '.join(plan.pending_info)}")
            self.pending_label.show()
        else:
            self.pending_label.setText("")
            self.pending_label.hide()
        self.show()


__all__ = ["TaskProgressWidget"]
