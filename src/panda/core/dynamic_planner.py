"""Planejador dinâmico e progressivo de tarefas (Etapa 2.7).

Converte objetivos em linguagem natural e observações sanitizadas em um `TaskPlan`
estruturado, preservando estritamente objetivo, restrições e escopo autorizados.
Nunca é acionado para comandos simples.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from panda.core.task_runner import TaskLimits, TaskMetrics, TaskPlan, TaskStep
from panda.registry.autonomy import (
    HARD_BLOCKED_ACTIONS,
    detect_prompt_injection,
    wrap_untrusted_content,
)


class PlannedStepDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(..., min_length=1, max_length=80)
    description: str = Field(default="", max_length=240)
    arguments: dict[str, Any] = Field(default_factory=dict)


class DynamicPlanDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: str = Field(..., min_length=1, max_length=400)
    application: str = Field(default="", max_length=120)
    constraints: list[str] = Field(default_factory=list)
    steps: list[PlannedStepDraft] = Field(default_factory=list)
    completion_criteria: list[str] = Field(default_factory=list)


def _extract_json_object(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def _filter_steps(
    drafts: list[PlannedStepDraft],
    *,
    allowed_actions: frozenset[str] | set[str] | None,
    start_index: int = 1,
    max_steps: int = 12,
) -> tuple[list[TaskStep], list[str]]:
    allowed_norm = {a.strip().casefold() for a in allowed_actions if a} if allowed_actions else None
    steps: list[TaskStep] = []
    rejected: list[str] = []

    for idx, item in enumerate(drafts, start=start_index):
        action_name = item.action.strip()
        norm = action_name.casefold()
        if norm in HARD_BLOCKED_ACTIONS:
            rejected.append(action_name)
            continue
        if allowed_norm is not None and norm not in allowed_norm:
            rejected.append(action_name)
            continue
        steps.append(
            TaskStep(
                step_id=f"dyn_step_{idx}",
                kind="action",
                description=item.description.strip() or f"Executar {action_name}",
                params={"action_name": action_name, "arguments": dict(item.arguments)},
            )
        )
        if len(steps) >= max_steps:
            break

    return steps, rejected


class DynamicTaskPlanner:
    """Cria e revisa planos dinâmicos com `gemma4:12b` (ou callable injetado em testes)."""

    def __init__(
        self,
        model_call: Callable[[str], str],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model_call = model_call
        self._clock = clock

    def build_prompt(
        self,
        goal: str,
        *,
        observation_json: str = "",
        constraints: tuple[str, ...] = (),
        authorized_apps: tuple[str, ...] = (),
        allowed_actions: tuple[str, ...] = (),
        revision_reason: str = "",
    ) -> tuple[str, list[str]]:
        injection_hits = detect_prompt_injection(observation_json) if observation_json else []
        parts = [
            "Você é o planejador de tarefas da Panda. Responda APENAS em JSON válido no formato:",
            '{"goal":"...","application":"...","constraints":[...],"steps":[{"action":"...","description":"...","arguments":{}}],"completion_criteria":[...]}',
            f"Objetivo do usuário: {goal}",
        ]
        if authorized_apps:
            parts.append(f"Aplicativos autorizados (imutável): {', '.join(authorized_apps)}")
        if constraints:
            parts.append(f"Restrições do usuário (imutáveis): {', '.join(constraints)}")
        if allowed_actions:
            parts.append(f"Ações permitidas: {', '.join(allowed_actions)}")
        if revision_reason:
            parts.append(f"Motivo da revisão das etapas futuras: {revision_reason}")
        if observation_json:
            parts.append(wrap_untrusted_content("ui_observation", observation_json))
        return "\n".join(parts), injection_hits

    def build_plan(
        self,
        goal: str,
        *,
        observation: dict[str, Any] | str | None = None,
        allowed_actions: tuple[str, ...] = (),
        constraints: tuple[str, ...] = (),
        authorized_apps: tuple[str, ...] = (),
        scope: str = "",
        limits: TaskLimits | None = None,
    ) -> TaskPlan:
        """Gera um `TaskPlan` validado preservando restrições e escopo originais."""
        started = self._clock()
        obs_str = (
            json.dumps(observation, ensure_ascii=False)
            if isinstance(observation, dict)
            else str(observation or "")
        )
        prompt, injection_hits = self.build_prompt(
            goal,
            observation_json=obs_str,
            constraints=constraints,
            authorized_apps=authorized_apps,
            allowed_actions=allowed_actions,
        )
        raw_reply = self._model_call(prompt)
        draft = DynamicPlanDraft.model_validate_json(_extract_json_object(raw_reply))

        plan_limits = limits or TaskLimits()
        allowed_set = set(allowed_actions) if allowed_actions else None
        steps, rejected = _filter_steps(
            draft.steps,
            allowed_actions=allowed_set,
            max_steps=plan_limits.max_steps,
        )
        # Mantém estritamente as restrições e apps autorizados fornecidos pelo chamador.
        final_constraints = tuple(constraints) if constraints else tuple(draft.constraints)
        final_apps = tuple(authorized_apps) if authorized_apps else ((draft.application,) if draft.application else ())
        elapsed_ms = (self._clock() - started) * 1000.0

        shared: dict[str, Any] = {}
        if final_apps:
            shared["target_app"] = final_apps[0]
        if rejected:
            shared["rejected_actions"] = rejected
        if injection_hits:
            shared["injection_signals"] = injection_hits

        return TaskPlan(
            task_id=uuid.uuid4().hex[:12],
            goal=goal,
            steps=steps,
            shared_data=shared,
            constraints=final_constraints,
            authorized_apps=final_apps,
            scope=scope or (final_apps[0] if final_apps else ""),
            completion_criteria=tuple(draft.completion_criteria),
            limits=plan_limits,
            metrics=TaskMetrics(planning_ms=elapsed_ms, inference_count=1),
        )

    def revise_plan(
        self,
        plan: TaskPlan,
        *,
        observation: dict[str, Any] | str | None = None,
        reason: str = "",
        allowed_actions: tuple[str, ...] = (),
    ) -> list[TaskStep]:
        """Replaneja apenas etapas futuras mantendo objetivo, restrições e permissões intactos."""
        started = self._clock()
        obs_str = (
            json.dumps(observation, ensure_ascii=False)
            if isinstance(observation, dict)
            else str(observation or "")
        )
        prompt, injection_hits = self.build_prompt(
            plan.goal,
            observation_json=obs_str,
            constraints=plan.constraints,
            authorized_apps=plan.authorized_apps,
            allowed_actions=allowed_actions,
            revision_reason=reason,
        )
        raw_reply = self._model_call(prompt)
        draft = DynamicPlanDraft.model_validate_json(_extract_json_object(raw_reply))

        remaining = max(1, plan.limits.max_steps - plan.current_index)
        allowed_set = set(allowed_actions) if allowed_actions else None
        new_steps, rejected = _filter_steps(
            draft.steps,
            allowed_actions=allowed_set,
            start_index=plan.current_index + 1,
            max_steps=remaining,
        )
        if new_steps:
            plan.revise_future_steps(new_steps)
        if rejected:
            plan.shared_data.setdefault("rejected_actions", []).extend(rejected)
        if injection_hits:
            plan.shared_data.setdefault("injection_signals", []).extend(injection_hits)
        plan.metrics.planning_ms += (self._clock() - started) * 1000.0
        plan.metrics.inference_count += 1
        return new_steps


__all__ = [
    "DynamicPlanDraft",
    "DynamicTaskPlanner",
    "PlannedStepDraft",
]
