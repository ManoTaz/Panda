"""Testes das janelas flutuantes TextDisplayDialog, QuickInputDialog e ação show_text_window."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from pydantic import ValidationError
from PySide6.QtWidgets import QApplication

from panda.actions.core_actions import register_core_actions
from panda.ai.base import CommandInterpreter, ExecuteActions
from panda.ai.tool_catalog import select_tools
from panda.config import PandaConfig
from panda.core.orchestrator import PandaOrchestrator
from panda.gui.quick_dialogs import QuickInputDialog, TextDisplayDialog
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionValidationError, SafetyLevel, ToolCall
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


def _app() -> QApplication:
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return QApplication([])


def test_text_display_dialog_and_copy_all():
    app = _app()
    dlg = TextDisplayDialog("Receita", "Ingredientes: frango e creme.")
    assert dlg.windowTitle() == "Receita"
    assert dlg.text_edit.toPlainText() == "Ingredientes: frango e creme."
    assert dlg.text_edit.isReadOnly() is True

    dlg.copy_button.click()
    assert dlg.copy_button.text() == "Copiado!"
    assert app.clipboard().text() == "Ingredientes: frango e creme."
    dlg.close()


def test_quick_input_dialog_confirm_and_cancel():
    _app()
    dlg_ok = QuickInputDialog("Qual pasta?", mode="folder", initial_text=r"C:\Projetos")
    assert dlg_ok.result_text() is None
    dlg_ok.line_edit.setText(r"C:\Projetos\Panda")
    dlg_ok.confirm_button.click()
    assert dlg_ok.result_text() == r"C:\Projetos\Panda"
    dlg_ok.close()

    dlg_cancel = QuickInputDialog("Digite algo:", mode="text")
    dlg_cancel.line_edit.setText("ignorado")
    dlg_cancel.cancel_button.click()
    assert dlg_cancel.result_text() is None
    dlg_cancel.close()


def test_show_text_window_action_callback_and_catalog(tmp_path: Path):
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
        spec = registry.get("show_text_window")
        assert spec.safety_level == SafetyLevel.SAFE
        assert spec.requires_confirmation is False

        # extra="forbid"
        with pytest.raises((ActionValidationError, ValidationError)):
            registry.validate_call("show_text_window", {"title": "T", "content": "C", "extra_field": 1})

        # Dispara callback on_show_text_window via PandaOrchestrator
        shown: list[tuple[str, str]] = []

        class _ShowInterp(CommandInterpreter):
            def interpret(self, ctx, tools):
                return ExecuteActions(
                    calls=[ToolCall(name="show_text_window", arguments={"title": "Resumo", "content": "Texto final"})]
                )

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
            interpreter=_ShowInterp(),
            tts_engine=NullTTSEngine(),
        )
        orch.on_show_text_window = lambda title, content: shown.append((title, content))
        res = orch.process_text("exibe o resumo no cartão pra copiar", source="voice", speak=False)
        assert shown == [("Resumo", "Texto final")]
        assert "Resumo" in res.message

        # Catálogo dinâmico
        tools = [{"function": {"name": n}} for n in ("show_text_window", "set_volume")]
        sel = {t["function"]["name"] for t in select_tools("exibir texto na janela para copiar", tools)}
        assert "show_text_window" in sel
    finally:
        db.close()
