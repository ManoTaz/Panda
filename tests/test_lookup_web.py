"""Testes para a ação `lookup_web` (pesquisa instintiva via SearXNG sem abrir navegador)."""

from __future__ import annotations

from pathlib import Path

from panda import research
from panda.actions.core_actions import register_core_actions
from panda.ai.base import CommandInterpreter, ExecuteActions, InterpretationContext
from panda.ai.prompts import build_system_prompt
from panda.ai.tool_catalog import select_tools
from panda.config import PandaConfig
from panda.core.orchestrator import PandaOrchestrator
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, SafetyLevel, ToolCall
from panda.registry.security import ConfirmationGate
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.tts.base import NullTTSEngine


class _LookupInterpreter(CommandInterpreter):
    def __init__(self, query: str) -> None:
        self.query = query

    def interpret(self, ctx: InterpretationContext, tools):
        return ExecuteActions(calls=[ToolCall(name="lookup_web", arguments={"query": self.query})])


def test_lookup_web_action_validation_and_sensitive_block(tmp_path: Path, monkeypatch):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        registry = FunctionRegistry()
        deps = ActionDependencies(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=registry,
            confirmation_gate=ConfirmationGate(),
        )
        register_core_actions(registry, deps)
        spec = registry.get("lookup_web")
        assert spec.safety_level == SafetyLevel.SAFE
        assert spec.requires_confirmation is False

        # Consulta normal
        s_ok, v_ok = registry.validate_call("lookup_web", {"query": "The Running Free banda"})
        res_ok = s_ok.handler(v_ok)
        assert res_ok.success is True
        assert res_ok.data["lookup_query"] == "The Running Free banda"

        # Consulta sensível -> recusada
        monkeypatch.setattr(research, "sensitive", lambda q: "cpf" in q.casefold())
        s_sens, v_sens = registry.validate_call("lookup_web", {"query": "meu cpf 12345678900"})
        res_sens = s_sens.handler(v_sens)
        assert res_sens.success is False
        assert res_sens.error_code == "sensitive_query"
    finally:
        db.close()


def test_lookup_web_orchestrator_runs_searxng_without_browser(tmp_path: Path, monkeypatch):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        registry = FunctionRegistry()
        deps = ActionDependencies(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=registry,
            confirmation_gate=ConfirmationGate(),
        )
        register_core_actions(registry, deps)
        orch = PandaOrchestrator(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=registry,
            confirmation_gate=ConfirmationGate(),
            interpreter=_LookupInterpreter("The Running Free banda"),
            tts_engine=NullTTSEngine(),
        )
        searched: list[str] = []

        def _fake_search(query, endpoint, interpreter, cancelled, *, deep=False, links=(), document=""):
            searched.append(query)
            return research.SearchResult(
                answer="'The Running Free' é uma música da banda Coheed and Cambria.",
                sources=[("Wikipedia", "https://en.wikipedia.org/wiki/The_Running_Free")],
            )

        monkeypatch.setattr(research, "search", _fake_search)
        res = orch.process_text("De que banda é a música The Running Free?", source="voice", speak=False)
        assert searched == ["The Running Free banda"]
        assert "Coheed and Cambria" in res.message
        assert res.sources == [("Wikipedia", "https://en.wikipedia.org/wiki/The_Running_Free")]
    finally:
        db.close()


def test_lookup_web_in_tool_catalog_and_prompt():
    tools = [
        {"function": {"name": name}}
        for name in ("play_music", "set_volume", "lookup_web", "search_web", "open_website")
    ]
    sel1 = {t["function"]["name"] for t in select_tools("De que banda é a música The Running Free?", tools)}
    sel2 = {t["function"]["name"] for t in select_tools("Qual o significado dessa letra?", tools)}
    sel_vol = {t["function"]["name"] for t in select_tools("aumenta o volume", tools)}
    assert "lookup_web" in sel1
    assert "lookup_web" in sel2
    assert "lookup_web" not in sel_vol
    assert "lookup_web" in build_system_prompt(InterpretationContext(user_text="oi"))
