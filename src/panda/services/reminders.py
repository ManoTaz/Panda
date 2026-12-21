"""Serviço local de alarmes, temporizadores e lembretes (Fase 4.2).

100% offline, persistido no cofre SQLite via `RemindersRepo`, com tratamento
seguro para lembretes vencidos após suspensão ou reinicialização do PC.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from panda.storage.models import ReminderEntry
from panda.storage.repositories import RemindersRepo

OVERDUE_GRACE_SECONDS = 120.0


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_iso_utc(raw: str) -> datetime:
    cleaned = (raw or "").strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    return _ensure_utc(dt)


@dataclass(frozen=True)
class StartupOverdueResult:
    """Resultado da checagem de lembretes vencidos ao iniciar a Panda."""

    due_now: list[ReminderEntry]
    missed: list[ReminderEntry]
    summary_message: str | None = None


class RemindersService:
    """Gerencia ciclo de vida, disparo idempotente e soneca de lembretes locais."""

    def __init__(self, repo: RemindersRepo, *, overdue_grace_s: float = OVERDUE_GRACE_SECONDS) -> None:
        self._repo = repo
        self.overdue_grace_s = max(0.0, float(overdue_grace_s))

    def set_timer(
        self,
        duration_minutes: float,
        label: str = "Temporizador",
        *,
        now: datetime | None = None,
    ) -> ReminderEntry:
        base = _ensure_utc(now)
        mins = max(0.1, min(float(duration_minutes), 1440.0))
        trigger_at = (base + timedelta(minutes=mins)).isoformat()
        title = " ".join((label or "").split()).strip() or "Temporizador"
        return self._repo.create(ReminderEntry(kind="timer", title=title, trigger_at=trigger_at))

    def set_alarm_or_reminder(
        self,
        title: str,
        trigger_at_iso: str,
        *,
        kind: Literal["alarm", "reminder"] = "reminder",
    ) -> ReminderEntry:
        parsed = _parse_iso_utc(trigger_at_iso)
        clean_title = " ".join((title or "").split()).strip() or "Lembrete"
        return self._repo.create(
            ReminderEntry(kind=kind, title=clean_title, trigger_at=parsed.isoformat())
        )

    def check_overdue_on_startup(self, now: datetime | None = None) -> StartupOverdueResult:
        """Separa vencidos recentes (dispara agora) dos antigos (> 120s -> `missed` + resumo)."""
        ref = _ensure_utc(now)
        due_now: list[ReminderEntry] = []
        missed: list[ReminderEntry] = []

        for entry in self._repo.list_pending():
            if entry.id is None:
                continue
            try:
                trig = _parse_iso_utc(entry.trigger_at)
            except ValueError:
                continue
            age_s = (ref - trig).total_seconds()
            if age_s < 0:
                continue
            if age_s <= self.overdue_grace_s:
                if self._repo.mark_fired(entry.id):
                    due_now.append(entry.model_copy(update={"status": "fired"}))
            else:
                if self._repo.mark_missed(entry.id):
                    missed.append(entry.model_copy(update={"status": "missed"}))

        summary: str | None = None
        if missed:
            names = ", ".join(m.title for m in missed[:5])
            extra = f" e mais {len(missed) - 5}" if len(missed) > 5 else ""
            plural = "lembretes" if len(missed) > 1 else "lembrete"
            verb = "venceram" if len(missed) > 1 else "venceu"
            summary = (
                f"Enquanto o PC estava desligado ou suspenso, {verb} {len(missed)} {plural}: "
                f"{names}{extra}."
            )
        return StartupOverdueResult(due_now=due_now, missed=missed, summary_message=summary)

    def poll_due(self, now: datetime | None = None) -> list[ReminderEntry]:
        """Retorna e marca como `fired` todos os itens pendentes cujo horário já chegou."""
        ref = _ensure_utc(now)
        fired: list[ReminderEntry] = []
        for entry in self._repo.list_pending():
            if entry.id is None:
                continue
            try:
                trig = _parse_iso_utc(entry.trigger_at)
            except ValueError:
                continue
            if trig <= ref and self._repo.mark_fired(entry.id):
                fired.append(entry.model_copy(update={"status": "fired"}))
        return fired

    def snooze(
        self,
        reminder_id: int,
        minutes: int = 10,
        *,
        now: datetime | None = None,
    ) -> ReminderEntry | None:
        base = _ensure_utc(now)
        mins = max(1, min(int(minutes), 240))
        new_trigger = (base + timedelta(minutes=mins)).isoformat()
        return self._repo.reschedule(int(reminder_id), new_trigger)

    def list_reminders(self, *, include_missed: bool = True) -> tuple[list[ReminderEntry], list[ReminderEntry]]:
        pending = self._repo.list_pending()
        missed = self._repo.list_missed() if include_missed else []
        return pending, missed

    def cancel_by_query_or_id(self, query_or_id: str) -> ReminderEntry | None:
        raw = (query_or_id or "").strip()
        if not raw:
            return None
        if raw.isdigit():
            target = self._repo.get_by_id(int(raw))
            if target is not None and target.id is not None and self._repo.cancel(target.id):
                return target.model_copy(update={"status": "cancelled"})
            return None
        needle = raw.casefold()
        for entry in self._repo.list_pending() + self._repo.list_missed():
            if entry.id is not None and needle in entry.title.casefold():
                if self._repo.cancel(entry.id):
                    return entry.model_copy(update={"status": "cancelled"})
        return None


__all__ = [
    "OVERDUE_GRACE_SECONDS",
    "RemindersService",
    "StartupOverdueResult",
]
