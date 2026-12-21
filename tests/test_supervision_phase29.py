"""Testes unitários da Etapa 2.9 — Supervisão, autonomia e parada de emergência."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from panda.config import PandaConfig
from panda.core.task_runner import TaskPlan, TaskStatus, TaskStep
from panda.gui.floating_avatar import FloatingAvatarWidget
from panda.gui.task_progress import TaskProgressWidget
from panda.gui.views.preferences_view import PreferencesView
from panda.gui.views.status_view import StatusView
from panda.storage.database import DatabaseManager
from panda.storage.repositories import SettingsRepo
from panda.verification import VerificationStatus


@pytest.fixture
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_task_progress_widget_updates_and_emits_signals(qapp: QApplication):
    widget = TaskProgressWidget()
    assert widget.isHidden() is True

    emitted: list[str] = []
    widget.pause_requested.connect(lambda: emitted.append("pause"))
    widget.resume_requested.connect(lambda: emitted.append("resume"))
    widget.emergency_stop_requested.connect(lambda: emitted.append("emergency"))

    plan = TaskPlan(
        task_id="t9",
        goal="Criar documento 1920x1080",
        steps=[
            TaskStep("s1", "action", "Abrir editor", status=VerificationStatus.VERIFIED),
            TaskStep("s2", "action", "Clicar Novo", status=VerificationStatus.WAITING),
            TaskStep("s3", "action", "Confirmar dimensões"),
        ],
        current_index=1,
        status=TaskStatus.PAUSED,
        shared_data={"target_app": "editor.exe"},
        pending_info=["Aguardando confirmação"],
    )
    widget.update_from_plan(plan)
    assert widget.isHidden() is False
    assert "1920x1080" in widget.goal_label.text()
    assert "editor.exe" in widget.target_label.text()
    assert "1/3" in widget.completed_label.text()
    assert "Clicar Novo" in widget.current_step_label.text()
    assert "Confirmar dimensões" in widget.next_step_label.text()
    assert "Aguardando confirmação" in widget.pending_label.text()

    widget.pause_button.click()
    widget.resume_button.click()
    widget.emergency_button.click()
    assert emitted == ["pause", "resume", "emergency"]

    widget.update_from_plan(None)
    assert widget.isHidden() is True


def test_preferences_view_persists_autonomy_level_and_emergency_hotkey(qapp: QApplication, tmp_path: Path):
    cfg = PandaConfig(data_dir=tmp_path, db_path=tmp_path / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        settings_repo = SettingsRepo(db)
        reloaded = []
        orch = SimpleNamespace(
            config=cfg,
            reload_settings=lambda: reloaded.append(True),
            action_deps=None,
        )
        view = PreferencesView(settings_repo, orch)  # type: ignore[arg-type]
        assert view.autonomy_level_combo.currentData() == 2
        assert view.emergency_hotkey_input.text() == "Ctrl+Alt+Escape"

        idx_auto = view.autonomy_level_combo.findData(3)
        view.autonomy_level_combo.setCurrentIndex(idx_auto)
        view.emergency_hotkey_input.setText("Ctrl+Shift+F12")
        assert view.save_preferences() is True

        assert settings_repo.get("autonomy_level") == 3
        assert settings_repo.get("emergency_stop_hotkey") == "Ctrl+Shift+F12"
        assert reloaded == [True]
    finally:
        db.close()


def test_status_view_and_avatar_expose_emergency_stop(qapp: QApplication):
    status = StatusView()
    got: list[str] = []
    status.emergency_stop_requested.connect(lambda: got.append("status"))
    status.task_progress.emergency_button.click()
    assert got == ["status"]

    avatar = FloatingAvatarWidget()
    avatar.emergency_stop_requested.connect(lambda: got.append("avatar"))
    avatar._action_emergency.trigger()
    assert got == ["status", "avatar"]
