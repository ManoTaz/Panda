"""Testes unitários e de integração da Fase 4.2 — Alarmes, Temporizadores e Lembretes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from panda.actions.reminders import register_reminders_actions
from panda.ai.tool_catalog import select_tools
from panda.config import PandaConfig
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.services.reminders import RemindersService
from panda.storage.database import DatabaseManager
from panda.storage.models import ReminderEntry
from panda.storage.repositories import RemindersRepo


def _make_service(tmp_path: Path) -> tuple[DatabaseManager, RemindersRepo, RemindersService]:
    db = DatabaseManager(tmp_path / "reminders.db")
    db.initialize()
    repo = RemindersRepo(db)
    svc = RemindersService(repo)
    return db, repo, svc


def test_migration_v4_crud_and_snooze(tmp_path: Path):
    db, repo, svc = _make_service(tmp_path)
    try:
        assert db.applied_migrations() == [1, 2, 3, 4, 5]
        now = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)
        entry = svc.set_timer(0.5, label="Chá", now=now)
        assert entry.id is not None
        assert entry.kind == "timer"
        assert entry.status == "pending"

        snoozed = svc.snooze(entry.id, minutes=10, now=now)
        assert snoozed is not None
        assert snoozed.snooze_count == 1
        assert snoozed.status == "pending"

        pending, missed = svc.list_reminders()
        assert len(pending) == 1
        assert missed == []

        cancelled = svc.cancel_by_query_or_id("chá")
        assert cancelled is not None and cancelled.status == "cancelled"
        assert repo.list_pending() == []
    finally:
        db.close()


def test_poll_due_is_idempotent(tmp_path: Path):
    db, _repo, svc = _make_service(tmp_path)
    try:
        base = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)
        svc.set_timer(1.0, label="Alongar", now=base)

        assert svc.poll_due(now=base + timedelta(seconds=30)) == []
        fired_first = svc.poll_due(now=base + timedelta(seconds=61))
        assert len(fired_first) == 1
        assert fired_first[0].title == "Alongar"
        assert fired_first[0].status == "fired"

        # Segunda chamada nunca dispara o mesmo item novamente.
        assert svc.poll_due(now=base + timedelta(seconds=120)) == []
    finally:
        db.close()


def test_overdue_on_startup_recent_fires_and_old_groups_as_missed(tmp_path: Path):
    db, repo, svc = _make_service(tmp_path)
    try:
        now = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
        # Vencido há 30s -> dispara normalmente.
        repo.create(
            ReminderEntry(
                kind="timer",
                title="Café pronto",
                trigger_at=(now - timedelta(seconds=30)).isoformat(),
            )
        )
        # Vencidos há 2h -> viram missed com resumo agrupado único.
        repo.create(
            ReminderEntry(
                kind="alarm",
                title="Reunião 13h",
                trigger_at=(now - timedelta(hours=2)).isoformat(),
            )
        )
        repo.create(
            ReminderEntry(
                kind="reminder",
                title="Tomar água",
                trigger_at=(now - timedelta(hours=2, minutes=10)).isoformat(),
            )
        )

        res = svc.check_overdue_on_startup(now=now)
        assert [e.title for e in res.due_now] == ["Café pronto"]
        assert len(res.missed) == 2
        assert res.summary_message is not None
        assert "2 lembretes" in res.summary_message
        assert "Reunião 13h" in res.summary_message
        assert "Tomar água" in res.summary_message
        assert repo.list_pending() == []
    finally:
        db.close()


def test_reminders_actions_validation_and_tool_catalog(tmp_path: Path):
    db, _repo, _svc = _make_service(tmp_path)
    try:
        reg = FunctionRegistry()
        deps = ActionDependencies(
            config=PandaConfig(data_dir=tmp_path, db_path=tmp_path / "reminders.db"),
            db=db,
            settings_repo=None,  # type: ignore[arg-type]
            apps_repo=None,  # type: ignore[arg-type]
            sites_repo=None,  # type: ignore[arg-type]
            routines_repo=None,  # type: ignore[arg-type]
            history_repo=None,  # type: ignore[arg-type]
            registry=reg,
            confirmation_gate=None,  # type: ignore[arg-type]
        )
        register_reminders_actions(reg, deps)
        for name in ("set_timer", "set_alarm_or_reminder", "list_reminders", "cancel_reminder"):
            assert name in reg
            assert reg.get(name).requires_confirmation is False

        # extra="forbid"
        spec = reg.get("set_timer")
        with pytest.raises(ValidationError):
            spec.args_model(duration_minutes=5, extra_field="nao_permitido")

        tools = [{"function": {"name": s.name}} for s in reg.list_specs()] + [
            {"function": {"name": "change_volume"}},
        ]
        sel_timer = {t["function"]["name"] for t in select_tools("coloca um temporizador de 10 minutos", tools)}
        assert "set_timer" in sel_timer
        sel_rem = {t["function"]["name"] for t in select_tools("me lembra de estudar as 19h", tools)}
        assert "set_alarm_or_reminder" in sel_rem
        sel_vol = {t["function"]["name"] for t in select_tools("aumenta o volume", tools)}
        assert "set_timer" not in sel_vol
    finally:
        db.close()
