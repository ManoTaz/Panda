"""Ações de voz para alarmes, temporizadores e lembretes locais (Fase 4.2)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.services.reminders import RemindersService
from panda.storage.repositories import RemindersRepo


class _StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SetTimerArgs(_StrictArgs):
    duration_minutes: float = Field(..., ge=0.1, le=1440.0)
    label: str = Field(default="Temporizador", min_length=1, max_length=120)


class SetAlarmOrReminderArgs(_StrictArgs):
    title: str = Field(..., min_length=1, max_length=160)
    trigger_at_iso: str = Field(..., min_length=10, max_length=40)
    kind: Literal["alarm", "reminder"] = "reminder"


class ListRemindersArgs(_StrictArgs):
    include_missed: bool = True


class CancelReminderArgs(_StrictArgs):
    query_or_id: str = Field(..., min_length=1, max_length=120)


def _ensure_reminders_service(deps: ActionDependencies) -> RemindersService:
    svc = deps.reminders_service
    if svc is None:
        svc = RemindersService(RemindersRepo(deps.db))
        deps.reminders_service = svc
    return svc


def register_reminders_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Registra as 4 ações locais de alarmes, temporizadores e lembretes."""

    def handle_set_timer(args: SetTimerArgs) -> ActionResult:
        svc = _ensure_reminders_service(deps)
        entry = svc.set_timer(args.duration_minutes, label=args.label)
        if args.duration_minutes < 1:
            secs = round(args.duration_minutes * 60)
            dur_txt = f"{secs} segundo(s)"
        else:
            dur_txt = f"{args.duration_minutes:g} minuto(s)"
        return ActionResult(
            success=True,
            verified=True,
            message=f"Temporizador '{entry.title}' marcado para daqui a {dur_txt}.",
            data=entry.model_dump(mode="json"),
        )

    def handle_set_alarm(args: SetAlarmOrReminderArgs) -> ActionResult:
        svc = _ensure_reminders_service(deps)
        try:
            entry = svc.set_alarm_or_reminder(args.title, args.trigger_at_iso, kind=args.kind)
        except ValueError as exc:
            return ActionResult(
                success=False,
                error_code="invalid_datetime",
                message=f"Data ou horário inválido: {exc}",
            )
        label = "Alarme" if args.kind == "alarm" else "Lembrete"
        return ActionResult(
            success=True,
            verified=True,
            message=f"{label} '{entry.title}' salvo para {entry.trigger_at}.",
            data=entry.model_dump(mode="json"),
        )

    def handle_list(args: ListRemindersArgs) -> ActionResult:
        svc = _ensure_reminders_service(deps)
        pending, missed = svc.list_reminders(include_missed=args.include_missed)
        parts: list[str] = []
        if pending:
            parts.append(
                "Pendentes: " + ", ".join(f"#{r.id} {r.title}" for r in pending[:10]) + "."
            )
        if missed:
            parts.append(
                "Perdidos: " + ", ".join(f"#{r.id} {r.title}" for r in missed[:10]) + "."
            )
        if not parts:
            parts.append("Você não tem lembretes ou temporizadores pendentes.")
        return ActionResult(
            success=True,
            verified=True,
            message=" ".join(parts),
            data={
                "pending": [r.model_dump(mode="json") for r in pending],
                "missed": [r.model_dump(mode="json") for r in missed],
            },
        )

    def handle_cancel(args: CancelReminderArgs) -> ActionResult:
        svc = _ensure_reminders_service(deps)
        cancelled = svc.cancel_by_query_or_id(args.query_or_id)
        if cancelled is None:
            return ActionResult(
                success=False,
                error_code="reminder_not_found",
                message=f"Não encontrei lembrete pendente correspondente a '{args.query_or_id}'.",
            )
        return ActionResult(
            success=True,
            verified=True,
            message=f"Cancelei '{cancelled.title}'.",
            data=cancelled.model_dump(mode="json"),
        )

    registry.register(
        name="set_timer",
        description="Define um temporizador local (aceita fração de minuto, ex.: 0.5 = 30s).",
        args_model=SetTimerArgs,
        handler=handle_set_timer,
        safety_level=SafetyLevel.SAFE,
        category="reminders",
    )
    registry.register(
        name="set_alarm_or_reminder",
        description="Agenda um alarme ou lembrete local com data/hora ISO 8601.",
        args_model=SetAlarmOrReminderArgs,
        handler=handle_set_alarm,
        safety_level=SafetyLevel.SAFE,
        category="reminders",
    )
    registry.register(
        name="list_reminders",
        description="Lista temporizadores, alarmes e lembretes pendentes (e perdidos).",
        args_model=ListRemindersArgs,
        handler=handle_list,
        safety_level=SafetyLevel.SAFE,
        category="reminders",
    )
    registry.register(
        name="cancel_reminder",
        description="Cancela um alarme, temporizador ou lembrete por ID ou parte do título.",
        args_model=CancelReminderArgs,
        handler=handle_cancel,
        safety_level=SafetyLevel.SAFE,
        category="reminders",
    )


__all__ = ["register_reminders_actions"]
