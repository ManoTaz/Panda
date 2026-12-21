"""Motor de tarefas multi-etapas em memória (Fase 2.3).

Executa planos compostos de forma sequencial, reaproveitando resultados em memória,
pausando para prévia/confirmação ou ajuda do usuário, revalidando foco/janela via
UI Automation ao retomar e respeitando políticas anti-duplicação da Fase 2.2.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from panda.services.ui_automation import UIWindowSnapshot
from panda.verification import (
    VerificationOutcome,
    VerificationStatus,
    should_auto_retry,
    verify_window_ready,
)


class TaskStatus(str, Enum):
    """Ciclo de vida de uma tarefa multi-etapas em memória."""

    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass
class TaskStep:
    """Uma etapa executável dentro de um `TaskPlan`."""

    step_id: str
    kind: str
    description: str
    params: dict[str, Any] = field(default_factory=dict)
    status: VerificationStatus = VerificationStatus.WAITING
    output: Any = None
    pause_reason: str | None = None


@dataclass
class TaskPlan:
    """Plano de execução em memória (nunca persiste rascunhos sensíveis em disco)."""

    task_id: str
    goal: str
    steps: list[TaskStep]
    current_index: int = 0
    status: TaskStatus = TaskStatus.PENDING
    shared_data: dict[str, Any] = field(default_factory=dict)
    granted_permissions: set[str] = field(default_factory=set)
    pause_reason: str | None = None


@dataclass(frozen=True)
class StepResult:
    """Resultado retornado pelo handler de uma etapa."""

    verification: VerificationStatus = VerificationStatus.VERIFIED
    output: Any = None
    message: str = ""
    pause: bool = False
    pause_reason: str | None = None
    failed: bool = False


@dataclass(frozen=True)
class TaskRunResult:
    """Resumo retornado por `start`, `resume` ou `cancel`."""

    task_status: TaskStatus
    message: str
    verification: VerificationStatus
    pause_reason: str | None = None
    shared_data: dict[str, Any] = field(default_factory=dict)


StepHandler = Callable[[TaskPlan, TaskStep], StepResult]

_PREFIX_RE = (
    r"(?:(?:ei |ok )?panda[, ]+)?"
    r"(?:(?:por favor|voc[êe] pode|pode|consegue)[, ]+)*"
)
_CONNECTOR_RE = r"(?:\s*,\s*(?:e\s+|depois\s+|ent[ãa]o\s+|a[íi]\s+)?|\s+(?:e|depois|ent[ãa]o|a[íi])\s+)"
_WRITE_VERB_RE = r"(?:escrev[ae]|cri[ae]|fa[çc]a|faz|coloqu[ea]|coloca|anot[ea]|digit[ae]|redij[ae])"

_COMPOSITE_WITH_OPEN_RE = re.compile(
    rf"^{_PREFIX_RE}"
    r"(?:pesquis[ae]r?|busqu[ea]r?)\s+(?:sobre\s+|as\s+|os\s+|a\s+|o\s+)?(?P<query>.+?)"
    rf"{_CONNECTOR_RE}(?:abr[ae]r?|inici[ae]r?|foqu[ea]r?)\s+(?:o\s+|a\s+)?(?P<target>.+?)"
    rf"{_CONNECTOR_RE}(?P<write>{_WRITE_VERB_RE}\s+.+?)[.!?]*$",
    re.IGNORECASE,
)

_COMPOSITE_DIRECT_RE = re.compile(
    rf"^{_PREFIX_RE}"
    r"(?:pesquis[ae]r?|busqu[ea]r?)\s+(?:sobre\s+|as\s+|os\s+|a\s+|o\s+)?(?P<query>.+?)"
    rf"{_CONNECTOR_RE}(?P<write>{_WRITE_VERB_RE}\s+.+?)\s+(?:no|na|em)\s+(?:o\s+|a\s+)?(?P<target>[\w .-]+?)[.!?]*$",
    re.IGNORECASE,
)


def parse_composite_task(text: str) -> dict[str, str] | None:
    """Detecta pedidos compostos naturais com ou sem vírgula e com ou sem o verbo 'abra'."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None
    match = _COMPOSITE_WITH_OPEN_RE.match(cleaned) or _COMPOSITE_DIRECT_RE.match(cleaned)
    if not match:
        return None
    query = match.group("query").strip(" ,.")
    target = match.group("target").strip(" ,.")
    writing_prompt = match.group("write").strip(" ,.")
    if not query or not target or not writing_prompt:
        return None
    return {
        "query": query,
        "target_app": target,
        "writing_prompt": writing_prompt,
    }


_OPEN_AND_WRITE_RE = re.compile(
    rf"^{_PREFIX_RE}"
    r"(?:(?:abr[ae]r?|inici[ae]r?)\s+(?:o\s+|a\s+)?|(?:vai|v[áa]|foc[ae]|foqu[ea]|entr[ae])\s+(?:no|na|em)\s+(?:o\s+|a\s+)?)"
    r"(?P<target>[\w .-]+?)"
    rf"{_CONNECTOR_RE}(?:digit[ae]|escrev[ae]|cri[ae]|fa[çc]a|faz|coloqu[ea]|coloca|anot[ea]|inser[ea])\s+(?:o\s+texto\s+)?"
    r"(?P<text>.+?)[.!?]*$",
    re.IGNORECASE,
)

_TRAILING_LOCATION_RE = re.compile(
    r"\s+(?:na|no)\s+(?:minha|meu)\s+(?:nota|documento|arquivo|editor|rascunho)(?:\s+.+)?$",
    re.IGNORECASE,
)


def parse_open_and_write_task(text: str) -> dict[str, str] | None:
    """Detecta pedido composto sem pesquisa: 'abre/vai no <app> e digita/escreve <texto>'."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None
    # Não confundir com pedido que também pede pesquisa.
    if re.match(rf"^{_PREFIX_RE}(?:pesquis|busqu)", cleaned, re.IGNORECASE):
        return None
    match = _OPEN_AND_WRITE_RE.match(cleaned)
    if not match:
        return None
    target = match.group("target").strip(" ,.")
    raw_text = match.group("text").strip().strip('"“”')
    stripped = _TRAILING_LOCATION_RE.sub("", raw_text).strip().strip('"“”')
    draft_text = stripped if stripped else raw_text
    if not target or not draft_text:
        return None
    return {
        "target_app": target,
        "text": draft_text,
    }


def build_open_and_write_plan(
    *,
    goal: str,
    target_app: str,
    draft_text: str,
) -> TaskPlan:
    """Cria o `TaskPlan` de 3 etapas: abrir/focar -> prévia/confirmação -> inserir uma vez."""
    task_id = uuid.uuid4().hex[:12]
    steps = [
        TaskStep(
            step_id="open_or_focus_app",
            kind="open_or_focus_app",
            description=f"Abrir ou focar {target_app}",
            params={"target_app": target_app},
        ),
        TaskStep(
            step_id="confirm_preview",
            kind="confirm_preview",
            description="Exibir prévia e aguardar confirmação antes de inserir",
            params={},
        ),
        TaskStep(
            step_id="insert_text",
            kind="insert_text",
            description="Inserir o texto preparado no editor confirmado (uma única vez)",
            params={},
        ),
    ]
    return TaskPlan(
        task_id=task_id,
        goal=goal,
        steps=steps,
        shared_data={
            "target_app": target_app,
            "draft_text": draft_text,
        },
    )


def build_research_write_plan(
    *,
    goal: str,
    query: str,
    target_app: str,
    writing_prompt: str,
) -> TaskPlan:
    """Cria o `TaskPlan` padrão: pesquisar -> preparar texto -> abrir/focar -> prévia -> inserir."""
    task_id = uuid.uuid4().hex[:12]
    steps = [
        TaskStep(
            step_id="research",
            kind="research",
            description=f"Pesquisar sobre {query}",
            params={"query": query},
        ),
        TaskStep(
            step_id="prepare_text",
            kind="prepare_text",
            description="Preparar resumo organizado com base na pesquisa",
            params={"query": query, "writing_prompt": writing_prompt},
        ),
        TaskStep(
            step_id="open_or_focus_app",
            kind="open_or_focus_app",
            description=f"Abrir ou focar {target_app}",
            params={"target_app": target_app},
        ),
        TaskStep(
            step_id="confirm_preview",
            kind="confirm_preview",
            description="Exibir prévia e aguardar confirmação antes de inserir",
            params={},
        ),
        TaskStep(
            step_id="insert_text",
            kind="insert_text",
            description="Inserir o texto preparado no editor confirmado (uma única vez)",
            params={},
        ),
    ]
    return TaskPlan(
        task_id=task_id,
        goal=goal,
        steps=steps,
        shared_data={
            "query": query,
            "target_app": target_app,
            "writing_prompt": writing_prompt,
        },
    )


def build_app_macro_plan(
    *,
    routine_name: str,
    target_app: str,
    steps: list[dict[str, Any]],
    max_steps: int = 8,
) -> TaskPlan:
    """Cria um `TaskPlan` seguro para macro vinculada a aplicativo (máx. `max_steps` passos)."""
    if len(steps) > max_steps:
        raise ValueError(
            f"Macro '{routine_name}' excede o limite de {max_steps} passos ({len(steps)})."
        )
    task_id = uuid.uuid4().hex[:12]
    preview_lines = [
        f"{idx}. {s.get('action_name', 'acao')}" for idx, s in enumerate(steps, start=1)
    ]
    preview_text = (
        f"Prévia da macro '{routine_name}' para '{target_app}':\n"
        + "\n".join(preview_lines)
        + "\n\nPosso executar?"
    )
    task_steps = [
        TaskStep(
            step_id="open_or_focus_app",
            kind="open_or_focus_app",
            description=f"Abrir ou focar {target_app}",
            params={"target_app": target_app},
        ),
        TaskStep(
            step_id="confirm_preview",
            kind="confirm_preview",
            description="Exibir prévia da macro e aguardar confirmação",
            params={"preview_text": preview_text},
        ),
    ]
    for idx, step in enumerate(steps, start=1):
        action_name = str(step.get("action_name") or "").strip()
        task_steps.append(
            TaskStep(
                step_id=f"macro_step_{idx}",
                kind="action",
                description=f"Passo {idx}: {action_name}",
                params={
                    "action_name": action_name,
                    "arguments": dict(step.get("arguments") or {}),
                    "continue_on_error": bool(step.get("continue_on_error", False)),
                },
            )
        )
    return TaskPlan(
        task_id=task_id,
        goal=f"Executar macro '{routine_name}' em {target_app}",
        steps=task_steps,
        shared_data={
            "target_app": target_app,
            "routine_name": routine_name,
            "preview_text": preview_text,
            "is_app_macro": True,
        },
    )


class TaskRunner:
    """Orquestrador sequencial em memória para tarefas multi-etapas com pausa e retomada."""

    def __init__(
        self,
        *,
        handlers: dict[str, StepHandler] | None = None,
        uia_observer: Callable[[], UIWindowSnapshot] | None = None,
    ) -> None:
        self._handlers: dict[str, StepHandler] = dict(handlers or {})
        self.uia_observer: Callable[[], UIWindowSnapshot] | None = uia_observer
        self.active_task: TaskPlan | None = None

    def register_handler(self, kind: str, handler: StepHandler) -> None:
        self._handlers[kind] = handler

    def start(self, plan: TaskPlan) -> TaskRunResult:
        """Inicia a execução sequencial de um `TaskPlan` em memória."""
        self.active_task = plan
        plan.status = TaskStatus.RUNNING
        plan.pause_reason = None
        return self._run_loop(revalidating=False)

    def resume(
        self,
        *,
        approved: bool | None = None,
        user_text: str | None = None,
    ) -> TaskRunResult:
        """Retoma uma tarefa pausada, revalidando foco antes de qualquer escrita."""
        plan = self.active_task
        if plan is None or plan.status != TaskStatus.PAUSED:
            return TaskRunResult(
                task_status=TaskStatus.FAILED,
                message="Não há tarefa pausada para retomar.",
                verification=VerificationStatus.FAILED,
            )

        if user_text:
            plan.shared_data["last_user_note"] = user_text

        current_step = (
            plan.steps[plan.current_index]
            if 0 <= plan.current_index < len(plan.steps)
            else None
        )

        if current_step is not None and current_step.kind == "confirm_preview":
            if approved is False:
                return self.cancel("Inserção cancelada antes da escrita. Nenhum texto foi inserido.")
            if approved is True:
                current_step.status = VerificationStatus.VERIFIED
                current_step.pause_reason = None
                plan.granted_permissions.add("insert_text")
                plan.granted_permissions.add(f"step:{current_step.step_id}")
                plan.current_index += 1
        elif approved is True and current_step is not None:
            plan.granted_permissions.add(f"step:{current_step.step_id}")

        plan.status = TaskStatus.RUNNING
        plan.pause_reason = None
        return self._run_loop(revalidating=True)

    def update_target(self, new_target_app: str) -> TaskPlan | None:
        """Corrige o aplicativo de destino durante uma pausa e limpa o `hwnd` antigo."""
        plan = self.active_task
        cleaned = (new_target_app or "").strip()
        if plan is None or not cleaned:
            return None
        plan.shared_data["target_app"] = cleaned
        plan.shared_data.pop("target_hwnd", None)
        for idx, step in enumerate(plan.steps):
            if step.kind == "open_or_focus_app":
                step.params["target_app"] = cleaned
                step.status = VerificationStatus.WAITING
                step.pause_reason = None
                if plan.current_index > idx:
                    plan.current_index = idx
                break
        return plan

    def cancel(self, message: str = "Tarefa cancelada.") -> TaskRunResult:
        """Cancela a tarefa ativa e limpa o estado em memória."""
        plan = self.active_task
        if plan is None:
            return TaskRunResult(
                task_status=TaskStatus.CANCELLED,
                message="Não há tarefa ativa para cancelar.",
                verification=VerificationStatus.WAITING,
            )
        plan.status = TaskStatus.CANCELLED
        plan.pause_reason = None
        self.active_task = None
        return TaskRunResult(
            task_status=TaskStatus.CANCELLED,
            message=message,
            verification=VerificationStatus.WAITING,
        )

    def _run_loop(self, *, revalidating: bool) -> TaskRunResult:
        plan = self.active_task
        if plan is None:
            return TaskRunResult(
                task_status=TaskStatus.FAILED,
                message="Nenhuma tarefa ativa.",
                verification=VerificationStatus.FAILED,
            )

        last_message = ""
        last_verification = VerificationStatus.VERIFIED
        inserted_ids: set[str] = plan.shared_data.setdefault("_inserted_step_ids", set())

        while plan.current_index < len(plan.steps):
            step = plan.steps[plan.current_index]

            # Guarda estrita anti-duplicação: nunca reexecuta a mesma etapa insert_text.
            if step.kind == "insert_text" and step.step_id in inserted_ids:
                plan.current_index += 1
                continue

            # Revalidação obrigatória de foco/modal via UIA após pausa antes de inserir texto ou rodar macro.
            if (
                revalidating
                and (
                    step.kind == "insert_text"
                    or (step.kind == "action" and plan.shared_data.get("is_app_macro"))
                )
                and callable(self.uia_observer)
            ):
                ready = verify_window_ready(
                    self.uia_observer,
                    expected_process=plan.shared_data.get("target_app"),
                    expected_hwnd=plan.shared_data.get("target_hwnd"),
                )
                if ready.status != VerificationStatus.VERIFIED:
                    plan.status = TaskStatus.PAUSED
                    plan.pause_reason = ready.message
                    step.status = VerificationStatus.WAITING
                    step.pause_reason = ready.message
                    return TaskRunResult(
                        task_status=TaskStatus.PAUSED,
                        message=ready.message,
                        verification=ready.status,
                        pause_reason=ready.message,
                        shared_data=dict(plan.shared_data),
                    )
            revalidating = False

            handler = self._handlers.get(step.kind)
            if handler is None:
                plan.status = TaskStatus.FAILED
                msg = f"Etapa sem handler registrado: {step.kind}"
                step.status = VerificationStatus.FAILED
                self.active_task = None
                return TaskRunResult(
                    task_status=TaskStatus.FAILED,
                    message=msg,
                    verification=VerificationStatus.FAILED,
                    shared_data=dict(plan.shared_data),
                )

            try:
                result = handler(plan, step)
            except Exception as exc:
                plan.status = TaskStatus.FAILED
                step.status = VerificationStatus.FAILED
                msg = f"Falha na etapa '{step.description}': {exc}"
                self.active_task = None
                return TaskRunResult(
                    task_status=TaskStatus.FAILED,
                    message=msg,
                    verification=VerificationStatus.FAILED,
                    shared_data=dict(plan.shared_data),
                )

            step.output = result.output
            step.status = result.verification
            last_verification = result.verification
            if result.message:
                last_message = result.message

            if result.pause:
                plan.status = TaskStatus.PAUSED
                plan.pause_reason = result.pause_reason or result.message
                step.pause_reason = plan.pause_reason
                return TaskRunResult(
                    task_status=TaskStatus.PAUSED,
                    message=result.message or plan.pause_reason or "Tarefa pausada aguardando você.",
                    verification=result.verification,
                    pause_reason=plan.pause_reason,
                    shared_data=dict(plan.shared_data),
                )

            if result.failed:
                plan.status = TaskStatus.FAILED
                self.active_task = None
                return TaskRunResult(
                    task_status=TaskStatus.FAILED,
                    message=result.message or f"Não foi possível concluir: {step.description}.",
                    verification=VerificationStatus.FAILED,
                    shared_data=dict(plan.shared_data),
                )

            if step.kind == "action" and plan.shared_data.get("is_app_macro"):
                if result.verification in {VerificationStatus.SENT, VerificationStatus.INCONCLUSIVE}:
                    outcome = VerificationOutcome(
                        status=result.verification,
                        message=result.message,
                        method="uia" if self.uia_observer else "win32",
                        can_retry=False,
                    )
                    assert not should_auto_retry(
                        str(step.params.get("action_name") or "insert"),
                        outcome,
                    )
                    inserted_ids.add(step.step_id)
                    plan.current_index += 1
                    continue

            if step.kind == "insert_text":
                inserted_ids.add(step.step_id)
                outcome = VerificationOutcome(
                    status=result.verification,
                    message=result.message,
                    method="uia" if self.uia_observer else "win32",
                    can_retry=False,
                )
                # Nunca tenta repetir automaticamente escrita SENT ou INCONCLUSIVE.
                if result.verification in {VerificationStatus.SENT, VerificationStatus.INCONCLUSIVE}:
                    assert not should_auto_retry("insert", outcome)
                    plan.current_index += 1
                    continue

            plan.current_index += 1

        plan.status = TaskStatus.COMPLETED
        plan.pause_reason = None
        final_shared = dict(plan.shared_data)
        self.active_task = None
        return TaskRunResult(
            task_status=TaskStatus.COMPLETED,
            message=last_message or f"Tarefa concluída: {plan.goal}",
            verification=last_verification,
            shared_data=final_shared,
        )


__all__ = [
    "StepHandler",
    "StepResult",
    "TaskPlan",
    "TaskRunner",
    "TaskRunResult",
    "TaskStatus",
    "TaskStep",
    "build_app_macro_plan",
    "build_open_and_write_plan",
    "build_research_write_plan",
    "parse_composite_task",
    "parse_open_and_write_task",
]
