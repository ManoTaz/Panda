"""Testes da Fase 3.1 — Visão + Pesquisa, monitor primário padrão e tool_catalog."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from panda import research, vision
from panda.ai.base import CommandInterpreter, DirectReply
from panda.ai.tool_catalog import select_tools
from panda.config import PandaConfig
from panda.core.orchestrator import AssistantState, PandaOrchestrator
from panda.gui.vision import select_screen
from panda.registry.registry import FunctionRegistry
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


class _NoopInterp(CommandInterpreter):
    def interpret(self, ctx, tools):
        return DirectReply(message="ok")


def test_monitor_hint_and_automatic_screen_selection():
    assert vision.detect_monitor_hint("Analise a minha tela") == "primary"
    assert vision.detect_monitor_hint("Veja o erro no monitor 2") == "secondary"
    assert vision.detect_monitor_hint("Leia o monitor secundário") == "secondary"
    assert vision.detect_monitor_hint("Analise todos os monitores") == "all"

    s1 = SimpleNamespace(name="Primary")
    s2 = SimpleNamespace(name="Secondary")
    assert select_screen([s1, s2], s1, "primary") is s1
    assert select_screen([s1, s2], s1, "secondary") is s2
    assert select_screen([s1], s1, "secondary") is s1


def test_sanitize_screen_query_strips_pii():
    raw = (
        r"FileNotFoundError em C:\Users\Joao\Projetos\app.py "
        "contato joao@exemplo.com token sk-1234567890abcdef ip 192.168.1.10"
    )
    cleaned = vision.sanitize_screen_query(raw)
    assert "Joao" not in cleaned
    assert "<path>" in cleaned
    assert "joao@exemplo.com" not in cleaned
    assert "sk-1234567890abcdef" not in cleaned
    assert "192.168.1.10" not in cleaned
    assert "FileNotFoundError" in cleaned


def test_vision_research_flow_and_sensitive_confirmation(tmp_path: Path, monkeypatch):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        orch = PandaOrchestrator(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=FunctionRegistry(),
            confirmation_gate=ConfirmationGate(),
            interpreter=_NoopInterp(),
            tts_engine=NullTTSEngine(),
        )
        captured_modes: list[str] = []
        orch.vision_capture = lambda mode, prompt: (
            captured_modes.append(mode),
            [Image.new("RGB", (64, 64), "white")],
        )[1]

        searched: list[str] = []

        def _fake_search(query, endpoint, interpreter, cancelled, *, deep=False, links=(), document=""):
            searched.append(query)
            return research.SearchResult(
                answer="Para resolver ModuleNotFoundError, instale o pacote ausente.",
                sources=[("Python Docs", "https://docs.python.org")],
            )

        monkeypatch.setattr(research, "search", _fake_search)

        # 1. Caso normal -> extrai só erro curto, usa monitor primário e retorna fontes
        monkeypatch.setattr(
            vision,
            "analyze",
            lambda interp, prompt, images: r"ModuleNotFoundError: No module named 'foo' em C:\Users\Maria\app.py",
        )
        res = orch.process_text("Pesquise como resolver esse erro na minha tela", source="voice", speak=False)
        assert captured_modes[-1] == "screen:primary"
        assert "Maria" not in searched[-1]
        assert "ModuleNotFoundError" in searched[-1]
        assert "instale o pacote" in res.message
        assert res.sources == [("Python Docs", "https://docs.python.org")]

        # 2. Consulta ainda sensível -> exige confirmação explícita antes de pesquisar
        searched.clear()
        monkeypatch.setattr(vision, "analyze", lambda interp, prompt, images: "minha senha do banco 123456")
        monkeypatch.setattr(research, "sensitive", lambda q: "senha" in q)
        res_sens = orch.process_text("Pesquisa esse erro no monitor 2", source="voice", speak=False)
        assert captured_modes[-1] == "screen:secondary"
        assert res_sens.state == AssistantState.AWAITING_CONFIRMATION
        assert res_sens.confirmation_token is not None
        assert searched == []

        # Após confirmação, executa a pesquisa
        res_ok = orch.confirm_pending(res_sens.confirmation_token, approved=True, speak=False)
        assert len(searched) == 1
        assert res_ok.sources == [("Python Docs", "https://docs.python.org")]
    finally:
        db.close()


def test_tool_catalog_exposes_web_tools_for_lyrics_in_browser():
    tools = [
        {"function": {"name": name}}
        for name in ("play_music", "search_web", "open_website", "add_favorite_site", "research_and_write_task")
    ]
    selected = select_tools("procurar o significado da letra da música no navegador", tools)
    names = {t["function"]["name"] for t in selected}
    assert "search_web" in names
    assert "open_website" in names
