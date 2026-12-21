"""Testes dos ajustes de UX: task token mic, foco sem pausa, exclusão múltipla e app já aberto."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QApplication, QMessageBox

from panda.actions.apps import register_apps_actions
from panda.ai.base import CommandInterpreter, DirectReply
from panda.config import PandaConfig
from panda.core.orchestrator import (
    PandaOrchestrator,
    PipelineResult,
    PromptFollowupCapture,
    AssistantState,
)
from panda.core.task_runner import TaskPlan, TaskStatus, TaskStep
from panda.gui.main_window import MainWindow
from panda.gui.views.apps_view import AppsView
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.registry.security import ConfirmationGate
from panda.services.ui_automation import UIElementSnapshot, UIWindowSnapshot
from panda.services.window_manager import WindowInfo
from panda.storage.database import DatabaseManager
from panda.storage.models import RegisteredApp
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


class _NoopInterpreter(CommandInterpreter):
    def interpret(self, ctx, tools):
        return DirectReply(message="ok")


def test_task_token_opens_prompt_followup_capture(tmp_path: Path):
    _app()
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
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
        interpreter=_NoopInterpreter(),
        tts_engine=NullTTSEngine(),
    )
    window = MainWindow(orch, minimize_to_tray=False)
    try:
        plan = TaskPlan(
            task_id="abc123",
            goal="teste",
            steps=[TaskStep(step_id="confirm_preview", kind="confirm_preview", description="prévia")],
            status=TaskStatus.PAUSED,
        )
        orch.task_runner.active_task = plan
        submitted: list[object] = []
        window.worker.submit_voice = lambda speak=True, conversation=False, followup=None: (  # type: ignore[method-assign]
            submitted.append(followup),
            True,
        )[1]
        window._followup_request = PipelineResult(
            state=AssistantState.AWAITING_CONFIRMATION,
            status="awaiting_confirmation",
            transcript="abre o ruby e digita boa noite",
            message="Posso inserir?",
            confirmation_token="task:abc123",
        )
        window._listen_next_turn()
        assert len(submitted) == 1
        assert isinstance(submitted[0], PromptFollowupCapture)
    finally:
        window.force_quit = True
        window.shutdown()
        db.close()


def test_task_focus_or_open_app_never_pauses_when_uia_differs(tmp_path: Path):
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
            interpreter=_NoopInterpreter(),
            tts_engine=NullTTSEngine(),
        )
        orch.uia_observer = lambda: UIWindowSnapshot(
            hwnd=999,
            title="Outro App",
            process_name="outro.exe",
            focused_element=UIElementSnapshot(name="x", control_type="Pane"),
            coverage="limited",
        )
        plan = TaskPlan(
            task_id="t1",
            goal="abrir ruby",
            steps=[TaskStep(step_id="open_or_focus_app", kind="open_or_focus_app", description="abrir ruby")],
            shared_data={"target_app": "Ruby"},
        )
        # Monkeypatch sleep para teste instantâneo
        import panda.core.orchestrator as orch_mod

        orig_sleep = orch_mod.time.sleep
        orch_mod.time.sleep = lambda _s: None
        try:
            res = orch._task_focus_or_open_app(plan, plan.steps[0])
        finally:
            orch_mod.time.sleep = orig_sleep
        assert res.pause is False
        assert res.failed is False
    finally:
        db.close()


def test_apps_view_multi_select_batch_delete(tmp_path: Path, monkeypatch):
    _app()
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        repo = AppsRepo(db)
        for name in ("App Um", "App Dois", "App Tres"):
            repo.add_or_update(RegisteredApp(name=name, executable_path=rf"C:\Fake\{name}.exe"))

        view = AppsView(repo)
        assert view.table.rowCount() == 3

        # Seleciona linhas 0 e 2 (simulando Ctrl+Clique)
        sel_model = view.table.selectionModel()
        assert sel_model is not None
        idx0 = view.table.model().index(0, 0)
        idx2 = view.table.model().index(2, 0)
        sel_model.select(idx0, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        sel_model.select(idx2, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)

        prompts: list[str] = []
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda _p, _t, text, *_a: (prompts.append(text), QMessageBox.StandardButton.Yes)[1],
        )
        assert view.delete_selected() is True
        assert prompts and "2 aplicativos selecionados" in prompts[0]
        assert view.table.rowCount() == 1
    finally:
        db.close()


def test_open_app_focuses_existing_window_instead_of_relaunching(tmp_path: Path, monkeypatch):
    fake_exe = tmp_path / "ruby.exe"
    fake_exe.write_bytes(b"MZ")

    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        apps_repo = AppsRepo(db)
        apps_repo.add_or_update(RegisteredApp(name="Ruby", executable_path=str(fake_exe)))

        wm = MagicMock()
        wm.list_windows.return_value = [
            WindowInfo(hwnd=777, title="Ruby - Notas", pid=1234, process_name="ruby.exe")
        ]
        wm.focus_window.return_value = True

        registry = FunctionRegistry()
        deps = ActionDependencies(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=apps_repo,
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=registry,
            confirmation_gate=ConfirmationGate(),
            window_manager=wm,
        )
        register_apps_actions(registry, deps)

        popen_mock = MagicMock()
        monkeypatch.setattr("panda.actions.apps.subprocess.Popen", popen_mock)

        # 1. App já aberto -> foca sem abrir nova instância
        spec, validated = registry.validate_call("open_app", {"app_name": "Ruby"})
        res_open = spec.handler(validated)
        assert res_open.success is True
        assert "já estava aberto" in res_open.message
        wm.focus_window.assert_called_once_with(777)
        popen_mock.assert_not_called()

        # 2. App fechado -> abre normalmente
        wm.list_windows.return_value = []
        popen_mock.return_value = SimpleNamespace(poll=lambda: None)
        res_launch = spec.handler(validated)
        assert res_launch.success is True
        popen_mock.assert_called_once()
    finally:
        db.close()
