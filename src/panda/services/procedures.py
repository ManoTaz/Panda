"""Procedimentos aprendidos por demonstração explícita e opt-in (Etapa 2.10).

Nunca atua como keylogger nem faz monitoramento permanente. Grava apenas ações
semânticas autorizadas dentro de um único aplicativo, usando referências por papel/nome/
automation_id (nunca coordenadas absolutas) e salvando no cofre em
`Procedimentos/<app>/<nome>.json`.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from panda.core.task_runner import TaskPlan, TaskStep
from panda.registry.autonomy import HARD_BLOCKED_ACTIONS

ProcedureAction = Literal["click_element", "toggle_checkbox", "select_tab", "set_text_field"]


def _slugify(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value or "")
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_text.strip().casefold()).strip("_")
    return slug or "procedimento"


def _norm_proc(name: str | None) -> str:
    return (name or "").strip().casefold().removesuffix(".exe")


class ProcedureStep(BaseModel):
    """Etapa semântica de um procedimento (sem coordenadas absolutas)."""

    model_config = ConfigDict(extra="forbid")

    action: ProcedureAction
    role: str = Field(..., min_length=1, max_length=40)
    name: str = Field(default="", max_length=160)
    automation_id: str = Field(default="", max_length=120)
    value_template: str | None = Field(default=None, max_length=400)
    desired_state: bool | None = None
    note: str = Field(default="", max_length=240)
    parameter_name: str | None = Field(default=None, max_length=60)


class LearnedProcedure(BaseModel):
    """Definição revisável e editável de um procedimento aprendido."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    application: str = Field(..., min_length=1, max_length=80)
    description: str = Field(default="", max_length=400)
    parameters: list[str] = Field(default_factory=list)
    steps: list[ProcedureStep] = Field(default_factory=list)


class DemonstrationRecorder:
    """Grava etapas semânticas somente durante demonstração explícita autorizada."""

    def __init__(self, target_app: str, name: str, *, description: str = "") -> None:
        self.target_app = target_app.strip()
        self.name = name.strip()
        self.description = description.strip()
        self.active = False
        self.steps: list[ProcedureStep] = []
        self.parameters: list[str] = []

    def start(self, *, user_authorized: bool) -> None:
        if not user_authorized:
            raise PermissionError("A demonstração exige autorização explícita do usuário.")
        self.active = True
        self.steps.clear()
        self.parameters.clear()

    def record_step(
        self,
        *,
        source_app: str,
        action: ProcedureAction,
        role: str,
        name: str = "",
        automation_id: str = "",
        value_template: str | None = None,
        desired_state: bool | None = None,
        is_password: bool = False,
        parameter_name: str | None = None,
        note: str = "",
    ) -> bool:
        """Registra uma etapa semântica se estiver dentro do app autorizado e não for sensível."""
        if not self.active:
            raise RuntimeError("Nenhuma demonstração ativa.")
        if action in HARD_BLOCKED_ACTIONS or is_password:
            return False
        if _norm_proc(source_app) != _norm_proc(self.target_app):
            return False
        step = ProcedureStep(
            action=action,
            role=role,
            name=name.strip(),
            automation_id=automation_id.strip(),
            value_template=value_template,
            desired_state=desired_state,
            note=note.strip(),
            parameter_name=parameter_name.strip() if parameter_name else None,
        )
        self.steps.append(step)
        if step.parameter_name and step.parameter_name not in self.parameters:
            self.parameters.append(step.parameter_name)
        return True

    def stop(self) -> None:
        self.active = False

    def summarize(self) -> str:
        lines = [f"Procedimento '{self.name}' para '{self.target_app}' ({len(self.steps)} etapa(s)):"]
        for idx, step in enumerate(self.steps, start=1):
            label = step.name or step.automation_id or step.role
            lines.append(f"{idx}. {step.action} -> {step.role} '{label}'")
        return "\n".join(lines)

    def build_procedure(self) -> LearnedProcedure:
        return LearnedProcedure(
            name=self.name,
            application=self.target_app,
            description=self.description,
            parameters=list(self.parameters),
            steps=list(self.steps),
        )


class ProceduresStore:
    """Persistência segura em `data_dir/Procedimentos/<app>/<nome>.json`."""

    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir) / "Procedimentos"

    def _path_for(self, application: str, name: str) -> Path:
        app_slug = _slugify(_norm_proc(application))
        proc_slug = _slugify(name)
        target = (self.root / app_slug / f"{proc_slug}.json").resolve()
        root_resolved = self.root.resolve()
        if root_resolved not in target.parents:
            raise ValueError("Caminho de procedimento inválido.")
        return target

    def save(self, procedure: LearnedProcedure, *, user_confirmed: bool = False) -> Path:
        if not user_confirmed:
            raise PermissionError("Confirme o resumo do procedimento antes de salvar.")
        path = self._path_for(procedure.application, procedure.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(procedure.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return path

    def load(self, application: str, name: str) -> LearnedProcedure | None:
        path = self._path_for(application, name)
        if not path.is_file():
            return None
        return LearnedProcedure.model_validate_json(path.read_text(encoding="utf-8"))

    def list_procedures(self, application: str | None = None) -> list[LearnedProcedure]:
        if not self.root.exists():
            return []
        search_root = self.root / _slugify(_norm_proc(application)) if application else self.root
        if not search_root.exists():
            return []
        items: list[LearnedProcedure] = []
        for path in sorted(search_root.rglob("*.json")):
            try:
                items.append(LearnedProcedure.model_validate_json(path.read_text(encoding="utf-8")))
            except Exception:
                continue
        return items

    def delete(self, application: str, name: str) -> bool:
        path = self._path_for(application, name)
        if not path.is_file():
            return False
        path.unlink()
        return True


def build_procedure_plan(
    procedure: LearnedProcedure,
    *,
    params: dict[str, str] | None = None,
) -> TaskPlan:
    """Converte um procedimento aprendido em `TaskPlan` usando referências semânticas."""
    provided = dict(params or {})
    steps: list[TaskStep] = [
        TaskStep(
            step_id="open_or_focus_app",
            kind="open_or_focus_app",
            description=f"Abrir ou focar {procedure.application}",
            params={"target_app": procedure.application},
        )
    ]
    for idx, step in enumerate(procedure.steps, start=1):
        val = step.value_template
        if val:
            for key, pval in provided.items():
                val = val.replace(f"{{{key}}}", str(pval))
        elif step.parameter_name and step.parameter_name in provided:
            val = str(provided[step.parameter_name])
        steps.append(
            TaskStep(
                step_id=f"proc_step_{idx}",
                kind="semantic_ui_step",
                description=f"{step.action}: {step.name or step.automation_id or step.role}",
                params={
                    "action": step.action,
                    "role": step.role,
                    "name": step.name,
                    "automation_id": step.automation_id,
                    "value": val,
                    "desired_state": step.desired_state,
                },
            )
        )

    return TaskPlan(
        task_id=f"proc_{_slugify(procedure.name)[:12]}",
        goal=f"Executar procedimento '{procedure.name}' em {procedure.application}",
        steps=steps,
        authorized_apps=(procedure.application,),
        scope=procedure.application,
        shared_data={
            "target_app": procedure.application,
            "procedure_name": procedure.name,
            "is_learned_procedure": True,
        },
    )


__all__ = [
    "DemonstrationRecorder",
    "LearnedProcedure",
    "ProcedureAction",
    "ProcedureStep",
    "ProceduresStore",
    "build_procedure_plan",
]
