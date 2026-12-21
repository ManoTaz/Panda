"""Testes da Fase 3.4 — Memória de Longo Prazo + Aba 'Conhecimento'."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QApplication, QMessageBox

from panda.actions.memories import register_memories_actions
from panda.ai.base import CommandInterpreter, DirectReply, InterpretationContext
from panda.ai.prompts import build_system_prompt
from panda.ai.tool_catalog import select_tools
from panda.config import PandaConfig
from panda.core.orchestrator import PandaOrchestrator
from panda.gui.views.knowledge_view import KnowledgeView
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, SafetyLevel
from panda.registry.security import ConfirmationGate
from panda.storage.database import DatabaseManager
from panda.storage.models import MemoryEntry
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    MemoriesRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.tts.base import NullTTSEngine


def _app() -> QApplication:
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return QApplication([])


def test_memories_repo_crud_and_delete_many(tmp_path: Path):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        repo = MemoriesRepo(db)
        m1 = repo.add(MemoryEntry(category="preferencia", title="Café", content="Gosta de café sem açúcar."))
        m2 = repo.add(MemoryEntry(category="projeto", title="Panda", content="Assistente desktop em Python."))
        m3 = repo.add(MemoryEntry(category="fato", title="Time", content="Gosta de Godot."))

        assert len(repo.list_all()) == 3
        found = repo.search("café")
        assert len(found) == 1 and found[0].id == m1.id

        updated = repo.update(MemoryEntry(id=m2.id, category="projeto", title="Panda", content="Assistente pt-BR."))
        assert updated is not None and updated.content == "Assistente pt-BR."

        assert repo.delete(m1.id) is True
        assert repo.delete_many([m2.id, m3.id]) == 2
        assert repo.list_all() == []
    finally:
        db.close()


def test_memory_actions_prompt_injection_and_catalog(tmp_path: Path):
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
        register_memories_actions(registry, deps)

        assert registry.get("remember_info").safety_level == SafetyLevel.SAFE
        assert registry.get("remember_info").requires_confirmation is False
        assert registry.get("recall_memories").safety_level == SafetyLevel.SAFE
        assert registry.get("recall_memories").requires_confirmation is False
        assert registry.get("forget_memory").safety_level == SafetyLevel.MODERATE
        assert registry.get("forget_memory").requires_confirmation is True

        # Salvar
        s_rem, v_rem = registry.validate_call(
            "remember_info",
            {"content": "Prefiro respostas curtas", "category": "preferencia", "title": "Estilo"},
        )
        r_rem = s_rem.handler(v_rem)
        assert r_rem.success is True

        # Consultar
        s_rec, v_rec = registry.validate_call("recall_memories", {"query": "curtas"})
        r_rec = s_rec.handler(v_rec)
        assert r_rec.success is True
        assert "Prefiro respostas curtas" in r_rec.message

        # Injeção no prompt / InterpretationContext
        captured_ctx: list[InterpretationContext] = []

        from panda.ai.ollama_client import OllamaInterpreter

        class _SpyInterp(OllamaInterpreter):
            def interpret(self, ctx, tools):
                captured_ctx.append(ctx)
                return DirectReply(message="ok")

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
            interpreter=_SpyInterp(),
            tts_engine=NullTTSEngine(),
        )
        orch.process_text("tudo bem?", source="text", speak=False)
        assert captured_ctx and any("Prefiro respostas curtas" in m for m in captured_ctx[-1].memories)
        prompt = build_system_prompt(captured_ctx[-1])
        assert "Prefiro respostas curtas" in prompt

        # Esquecer
        s_fgt, v_fgt = registry.validate_call("forget_memory", {"query_or_id": "curtas"})
        r_fgt = s_fgt.handler(v_fgt)
        assert r_fgt.success is True

        # Catálogo
        tools = [{"function": {"name": n}} for n in ("remember_info", "recall_memories", "forget_memory", "set_volume")]
        sel = {t["function"]["name"] for t in select_tools("lembra que eu prefiro modo escuro", tools)}
        assert {"remember_info", "recall_memories", "forget_memory"}.issubset(sel)
    finally:
        db.close()


def test_knowledge_view_offscreen_interactions(tmp_path: Path, monkeypatch):
    _app()
    folder = tmp_path / "notas"
    folder.mkdir()
    (folder / "receita.md").write_text("# Bolo\nFarinha e açúcar.", encoding="utf-8")

    cfg = PandaConfig(data_dir=tmp_path / "cofre", db_path=tmp_path / "cofre" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        settings_repo = SettingsRepo(db)
        mem_repo = MemoriesRepo(db)
        mem_repo.add(MemoryEntry(category="projeto", title="Godot", content="Jogo 2D."))
        mem_repo.add(MemoryEntry(category="fato", title="Música", content="Gosta de rock."))

        class _NoopInterp(CommandInterpreter):
            def interpret(self, ctx, tools):
                return DirectReply(message="ok")

        orch = PandaOrchestrator(
            config=cfg,
            db=db,
            settings_repo=settings_repo,
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=FunctionRegistry(),
            confirmation_gate=ConfirmationGate(),
            interpreter=_NoopInterp(),
            tts_engine=NullTTSEngine(),
        )
        view = KnowledgeView(settings_repo, mem_repo, orch)
        try:
            # Pastas autorizadas
            assert view.add_folder(str(folder)) is True
            assert view.folders_list.count() == 1
            view.folders_list.item(0).setSelected(True)
            assert view.remove_selected_folders() == 1
            assert view.folders_list.count() == 0

            # Toggle da base de conhecimento
            view.kb_enabled_checkbox.setChecked(True)
            assert orch.config.knowledge_base_enabled is True

            # Exclusão múltipla de memórias
            assert view.memories_table.rowCount() == 2
            sel_model = view.memories_table.selectionModel()
            assert sel_model is not None
            sel_model.select(
                view.memories_table.model().index(0, 0),
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
            )
            sel_model.select(
                view.memories_table.model().index(1, 0),
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
            )
            monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_kw: QMessageBox.StandardButton.Yes)
            assert view.delete_selected_memories() == 2
            assert view.memories_table.rowCount() == 0
        finally:
            view.shutdown()
            view.close()
    finally:
        db.close()
