"""Ações de voz do Modo Foco (Fase 4.1)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.services.focus_mode import FocusModeService
from panda.storage.repositories import FocusRepo


class _StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartFocusModeArgs(_StrictArgs):
    goal: str = Field(..., min_length=1, max_length=160)
    duration_minutes: int = Field(default=25, ge=1, le=240)
    allowed_apps: list[str] | None = None


class StopFocusModeArgs(_StrictArgs):
    pass


class FocusTempExceptionArgs(_StrictArgs):
    app_name: str = Field(..., min_length=1, max_length=80)
    minutes: int = Field(default=5, ge=1, le=60)


class FocusStatusArgs(_StrictArgs):
    include_weekly_stats: bool = False


def _ensure_focus_service(deps: ActionDependencies) -> FocusModeService:
    svc = deps.focus_service
    if svc is None:
        repo = FocusRepo(deps.db) if deps.db is not None else None
        svc = FocusModeService(focus_repo=repo, config=deps.config)
        deps.focus_service = svc
    return svc


def register_focus_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Registra as 4 ações seguras do Modo Foco."""

    def handle_start(args: StartFocusModeArgs) -> ActionResult:
        svc = _ensure_focus_service(deps)
        session = svc.start_session(
            args.goal,
            duration_minutes=args.duration_minutes,
            allowed_apps=args.allowed_apps,
        )
        return ActionResult(
            success=True,
            verified=True,
            message=(
                f"Modo Foco ativado para '{session.goal}' por {session.planned_minutes} minutos. "
                "Vou te avisar se você se distrair!"
            ),
            data=svc.status_summary(),
        )

    def handle_stop(_args: StopFocusModeArgs) -> ActionResult:
        svc = _ensure_focus_service(deps)
        rec = svc.stop_session(completed=False)
        if rec is None:
            return ActionResult(
                success=False,
                error_code="no_active_focus_session",
                message="Não há nenhuma sessão de foco ativa no momento.",
            )
        focused_min = round(rec.focused_seconds / 60.0, 1)
        return ActionResult(
            success=True,
            verified=True,
            message=f"Modo Foco encerrado. Você ficou focado por {focused_min} minuto(s).",
            data=rec.model_dump(mode="json"),
        )

    def handle_exception(args: FocusTempExceptionArgs) -> ActionResult:
        svc = _ensure_focus_service(deps)
        try:
            proc = svc.add_temp_exception(args.app_name, minutes=args.minutes)
        except (RuntimeError, ValueError) as exc:
            return ActionResult(success=False, error_code="focus_exception_failed", message=str(exc))
        return ActionResult(
            success=True,
            verified=True,
            message=f"Beleza, liberei '{proc}' por {args.minutes} minuto(s).",
            data={"app": proc, "minutes": args.minutes},
        )

    def handle_status(args: FocusStatusArgs) -> ActionResult:
        svc = _ensure_focus_service(deps)
        data = svc.status_summary(include_weekly_stats=args.include_weekly_stats)
        parts: list[str] = []
        if data.get("active"):
            parts.append(
                f"Modo Foco ativo em '{data['goal']}': faltam {data['remaining_minutes']} min "
                f"({data['distraction_count']} distração(ões))."
            )
        else:
            parts.append("O Modo Foco não está ativo agora.")
        weekly = data.get("weekly_stats")
        if isinstance(weekly, dict):
            parts.append(
                f"Nos últimos {weekly['days']} dias: {weekly['session_count']} sessão(ões), "
                f"{weekly['focused_minutes']} min focado e {weekly['distraction_count']} distração(ões)."
            )
        return ActionResult(
            success=True,
            verified=True,
            message=" ".join(parts),
            data=data,
        )

    registry.register(
        name="start_focus_mode",
        description="Ativa uma sessão do Modo Foco com objetivo, duração em minutos e apps permitidos.",
        args_model=StartFocusModeArgs,
        handler=handle_start,
        safety_level=SafetyLevel.SAFE,
        category="focus",
    )
    registry.register(
        name="stop_focus_mode",
        description="Encerra a sessão atual do Modo Foco e salva as estatísticas locais.",
        args_model=StopFocusModeArgs,
        handler=handle_stop,
        safety_level=SafetyLevel.SAFE,
        category="focus",
    )
    registry.register(
        name="focus_temp_exception",
        description="Concede exceção temporária para usar um aplicativo durante o Modo Foco.",
        args_model=FocusTempExceptionArgs,
        handler=handle_exception,
        safety_level=SafetyLevel.SAFE,
        category="focus",
    )
    registry.register(
        name="focus_status",
        description="Mostra o tempo restante do Modo Foco e/ou o resumo semanal de estatísticas.",
        args_model=FocusStatusArgs,
        handler=handle_status,
        safety_level=SafetyLevel.SAFE,
        category="focus",
    )


__all__ = ["register_focus_actions"]
