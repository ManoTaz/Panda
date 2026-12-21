"""Testes da Fase 3.3 — Base de Conhecimento Pessoal (SQLite FTS5) + Visão em RAM."""

from __future__ import annotations

from pathlib import Path

from panda.actions.documents import _authorized_roots, register_documents_actions
from panda.ai.base import CommandInterpreter, DirectReply
from panda.ai.tool_catalog import select_tools
from panda.config import PandaConfig
from panda.core.orchestrator import PandaOrchestrator
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, SafetyLevel
from panda.registry.security import ConfirmationGate
from panda.services.knowledge_base import KnowledgeBaseIndex
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.tts.base import NullTTSEngine
from panda.vision import Answer as VisionAnswer, Request as VisionRequest


def test_knowledge_base_incremental_search_and_revocation(tmp_path: Path):
    folder_a = tmp_path / "pasta_a"
    folder_a.mkdir()
    receita = folder_a / "estrogonofe.md"
    receita.write_text(
        "# Estrogonofe de Frango\nUse peito de frango, creme de leite e ketchup.\n",
        encoding="utf-8",
    )
    # Credencial deve ser ignorada
    (folder_a / ".env").write_text("SECRET_TOKEN=xyz123", encoding="utf-8")
    (folder_a / "my_secret.md").write_text("segredo proibido", encoding="utf-8")

    kb = KnowledgeBaseIndex(tmp_path / "knowledge_index.db")

    # 1ª sincronização indexa apenas a receita
    s1 = kb.sync([folder_a])
    assert s1.indexed == 1
    assert s1.skipped == 0
    assert s1.removed == 0

    # 2ª sincronização não reindexa arquivo inalterado
    s2 = kb.sync([folder_a])
    assert s2.indexed == 0
    assert s2.skipped == 1

    # Busca encontra a receita citando arquivo e seção
    hits = kb.search("estrogonofe frango", limit=5)
    assert len(hits) == 1
    assert hits[0]["file_name"] == "estrogonofe.md"
    assert "Estrogonofe" in hits[0]["section"]
    assert "creme de leite" in hits[0]["snippet"]

    # Credenciais não foram indexadas
    assert kb.search("SECRET_TOKEN") == []
    assert kb.search("segredo proibido") == []

    # Revogação da pasta remove imediatamente do índice FTS5
    s3 = kb.sync([])
    assert s3.removed == 1
    assert kb.search("estrogonofe") == []


def test_authorized_roots_excludes_data_dir_root(tmp_path: Path):
    cfg = PandaConfig(data_dir=tmp_path / "cofre", db_path=tmp_path / "cofre" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        deps = ActionDependencies(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=FunctionRegistry(),
            confirmation_gate=ConfirmationGate(),
        )
        roots = [r.resolve() for r in _authorized_roots(deps)]
        assert (cfg.data_dir / "Documentos").resolve() in roots
        assert cfg.data_dir.resolve() not in roots
    finally:
        db.close()


def test_search_knowledge_base_action_disabled_enabled_and_catalog(tmp_path: Path):
    docs_dir = tmp_path / "cofre" / "Documentos"
    docs_dir.mkdir(parents=True)
    (docs_dir / "bolo.md").write_text("# Bolo de Cenoura\nCobertura de chocolate.\n", encoding="utf-8")

    cfg = PandaConfig(
        data_dir=tmp_path / "cofre",
        db_path=tmp_path / "cofre" / "panda.db",
        knowledge_base_enabled=False,
    )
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
        register_documents_actions(registry, deps)
        spec = registry.get("search_knowledge_base")
        assert spec.safety_level == SafetyLevel.SAFE
        assert spec.requires_confirmation is False

        # Desativada -> aviso claro
        s, v = registry.validate_call("search_knowledge_base", {"query": "bolo"})
        r_off = s.handler(v)
        assert r_off.success is False
        assert r_off.error_code == "knowledge_base_disabled"

        # Ativada -> indexa e encontra
        cfg.knowledge_base_enabled = True
        r_on = s.handler(v)
        assert r_on.success is True
        assert "bolo.md" in r_on.message

        # Catálogo dinâmico
        tools = [{"function": {"name": n}} for n in ("search_knowledge_base", "set_volume")]
        sel = {t["function"]["name"] for t in select_tools("qual a receita que eu salvei?", tools)}
        assert "search_knowledge_base" in sel
    finally:
        db.close()


def test_vision_reply_saved_in_ram_only_not_sqlite(tmp_path: Path, monkeypatch):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        history_repo = HistoryRepo(db)

        class _NoopInterp(CommandInterpreter):
            def interpret(self, ctx, tools):
                return DirectReply(message="ok")

        orch = PandaOrchestrator(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=history_repo,
            registry=FunctionRegistry(),
            confirmation_gate=ConfirmationGate(),
            interpreter=_NoopInterp(),
            tts_engine=NullTTSEngine(),
        )
        monkeypatch.setattr(orch._vision, "route", lambda mode, conv: VisionRequest("screen"))
        monkeypatch.setattr(
            orch._vision,
            "run",
            lambda *a, **kw: VisionAnswer(message="Está tocando The Running Free.", speech="The Running Free."),
        )

        res = orch.process_text("que música está na minha tela?", source="voice", speak=False)
        assert "The Running Free" in res.message

        # Está na RAM (context_window)
        turns = orch.context_window.get_recent_turns()
        assert len(turns) == 1
        assert "The Running Free" in turns[0].assistant_message

        # NÃO está gravado no SQLite
        assert history_repo.list_recent(limit=10) == []
    finally:
        db.close()
