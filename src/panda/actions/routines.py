"""Routine execution and listing actions."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import (
    ActionDependencies,
    ActionNotFoundError,
    ActionResult,
    ActionValidationError,
    SafetyLevel,
    ToolCall,
)
from panda.storage.models import Routine
from panda.storage.repositories import normalize_text


MAX_APP_MACRO_STEPS = 8


class RunRoutineArgs(BaseModel):
    """Arguments for `run_routine`."""

    model_config = ConfigDict(extra="forbid")
    routine_name: str = Field(
        ...,
        min_length=1,
        description="Nome ou frase-gatilho da rotina a executar.",
    )


class ListRoutinesArgs(BaseModel):
    """Arguments for `list_routines`."""

    model_config = ConfigDict(extra="forbid")


def _detect_routine_cycle(
    root: Routine,
    routines_repo: object,
) -> list[str] | None:
    """Detect direct or indirect `run_routine` cycles via DFS over `routines_repo`."""
    visiting: set[str] = set()
    visited: set[str] = set()
    stack_names: list[str] = []

    def _routine_key(item: Routine) -> str:
        return normalize_text(item.normalized_name or item.name)

    def _dfs(current: Routine) -> list[str] | None:
        key = _routine_key(current)
        if key in visiting:
            cycle_start = next(
                (idx for idx, n in enumerate(stack_names) if normalize_text(n) == key),
                0,
            )
            return [*stack_names[cycle_start:], current.name]
        if key in visited:
            return None

        visiting.add(key)
        stack_names.append(current.name)
        try:
            for step in current.steps:
                if step.action_name != "run_routine":
                    continue
                target_name = str(step.arguments.get("routine_name", "")).strip()
                if not target_name:
                    continue
                target = routines_repo.get_by_name_or_trigger(  # type: ignore[attr-defined]
                    target_name,
                    enabled_only=False,
                )
                if target is None:
                    continue
                cycle = _dfs(target)
                if cycle is not None:
                    return cycle
        finally:
            stack_names.pop()
            visiting.remove(key)

        visited.add(key)
        return None

    return _dfs(root)


def register_routines_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Register routine execution and discovery actions."""

    def handle_run_routine(args: RunRoutineArgs) -> ActionResult:
        routine = deps.routines_repo.get_by_name_or_trigger(
            args.routine_name,
            enabled_only=False,
        )
        if routine is None:
            return ActionResult(
                success=False,
                error_code="routine_not_found",
                message=f"Não encontrei nenhuma rotina chamada '{args.routine_name}'.",
            )

        if not routine.enabled:
            return ActionResult(
                success=False,
                error_code="routine_disabled",
                message=f"A rotina '{routine.name}' está desativada.",
            )

        if not routine.steps:
            return ActionResult(
                success=False,
                error_code="routine_empty",
                message=f"A rotina '{routine.name}' não possui passos configurados.",
            )

        cycle = _detect_routine_cycle(routine, deps.routines_repo)
        if cycle is not None:
            cycle_path = " -> ".join(cycle)
            return ActionResult(
                success=False,
                error_code="routine_cycle",
                message=(
                    f"Ciclo detectado na rotina '{routine.name}' ({cycle_path}); "
                    "execução bloqueada para evitar loop infinito."
                ),
            )

        if routine.target_app and len(routine.steps) > MAX_APP_MACRO_STEPS:
            return ActionResult(
                success=False,
                error_code="macro_too_long",
                message=(
                    f"A macro '{routine.name}' para '{routine.target_app}' excede o limite "
                    f"de {MAX_APP_MACRO_STEPS} passos ({len(routine.steps)} configurados)."
                ),
            )

        follow_up_calls: list[ToolCall] = []
        for idx, step in enumerate(routine.steps, start=1):
            try:
                deps.registry.validate_call(step.action_name, step.arguments)
            except (ActionNotFoundError, ActionValidationError) as exc:
                return ActionResult(
                    success=False,
                    error_code="invalid_routine_step",
                    message=(
                        f"Passo {idx} da rotina '{routine.name}' ({step.action_name}) "
                        f"é inválido: {exc}"
                    ),
                )

            follow_up_calls.append(
                ToolCall(
                    name=step.action_name,
                    arguments=dict(step.arguments),
                    continue_on_error=bool(step.continue_on_error),
                )
            )

        preview_lines = [
            f"{idx}. {step.action_name}"
            for idx, step in enumerate(routine.steps, start=1)
        ]
        if routine.target_app:
            return ActionResult(
                success=True,
                message=(
                    f"Prévia da macro '{routine.name}' para '{routine.target_app}' "
                    f"({len(routine.steps)} passo(s)): " + "; ".join(preview_lines) + "."
                ),
                data={
                    "routine_id": routine.id,
                    "routine_name": routine.name,
                    "target_app": routine.target_app,
                    "requires_preview": True,
                    "preview_lines": preview_lines,
                    "steps_count": len(routine.steps),
                    "actions": [s.action_name for s in routine.steps],
                },
                follow_up_calls=follow_up_calls,
                context_updates={"last_routine": routine.name, "last_app": routine.target_app},
            )

        return ActionResult(
            success=True,
            message=f"Iniciando rotina '{routine.name}' ({len(routine.steps)} passo(s)).",
            data={
                "routine_id": routine.id,
                "routine_name": routine.name,
                "steps_count": len(routine.steps),
                "actions": [s.action_name for s in routine.steps],
            },
            follow_up_calls=follow_up_calls,
            context_updates={"last_routine": routine.name},
        )

    def handle_list_routines(_args: ListRoutinesArgs) -> ActionResult:
        routines = deps.routines_repo.list_all(enabled_only=True)
        if not routines:
            return ActionResult(
                success=True,
                message="Nenhuma rotina habilitada cadastrada no momento.",
                data={"routines": []},
            )

        items_data: list[dict[str, object]] = []
        descriptions: list[str] = []
        for routine in routines:
            triggers = list(routine.trigger_phrases)
            items_data.append(
                {
                    "id": routine.id,
                    "name": routine.name,
                    "description": routine.description,
                    "trigger_phrases": triggers,
                    "steps_count": len(routine.steps),
                }
            )
            if triggers:
                descriptions.append(f"{routine.name} (gatilhos: {', '.join(triggers)})")
            else:
                descriptions.append(routine.name)

        return ActionResult(
            success=True,
            message=f"Rotinas disponíveis ({len(routines)}): {'; '.join(descriptions)}.",
            data={"routines": items_data},
        )

    registry.register(
        name="run_routine",
        description="Executa uma rotina multi-ação cadastrada pelo nome ou frase-gatilho.",
        args_model=RunRoutineArgs,
        handler=handle_run_routine,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="routines",
    )
    registry.register(
        name="list_routines",
        description="Lista as rotinas habilitadas e suas frases-gatilho.",
        args_model=ListRoutinesArgs,
        handler=handle_list_routines,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="routines",
    )


__all__ = ["MAX_APP_MACRO_STEPS", "register_routines_actions"]
