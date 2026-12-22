"""Black-box headless Qt tests for MainWindow, all 7 views, and PipelineWorker."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from panda.actions.registration import register_all_actions
from panda.ai.ollama_client import OllamaInterpreter
from panda.audio.capture import BufferCapture
from panda.config import PandaConfig
from panda.core.orchestrator import AssistantState, PandaOrchestrator
from panda.gui.main_window import MainWindow
from panda.gui.views import (
    AppsView,
    HistoryView,
    PreferencesView,
    RoutinesView,
    SitesView,
    StatusView,
    VoiceAISettingsView,
)
from panda.gui.views.status_view import STATE_LABELS_PTBR
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.registry.security import ConfirmationGate
from panda.storage.database import DatabaseManager
from panda.storage.models import CommandHistoryEntry, RegisteredApp
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.stt.faster_whisper_stt import MockSTTEngine
from panda.tts.base import NullTTSEngine


@pytest.fixture
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _pump_until(app: QApplication, predicate, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    app.processEvents()
    assert predicate(), "Timed out waiting for Qt async condition"


def _build_window(
    *,
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    confirmation_gate: ConfirmationGate,
    ollama_handler=None,
) -> tuple[MainWindow, PandaOrchestrator]:
    register_all_actions(registry, action_deps)

    def default_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "get_datetime", "arguments": {}}}],
                }
            },
        )

    orchestrator = PandaOrchestrator(
        config=panda_config,
        db=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        confirmation_gate=confirmation_gate,
        interpreter=OllamaInterpreter(
            transport=httpx.MockTransport(ollama_handler or default_handler)
        ),
        audio_capture=BufferCapture(),
        stt_engine=MockSTTEngine(),
        tts_engine=NullTTSEngine(),
    )
    window = MainWindow(orchestrator, minimize_to_tray=False)
    return window, orchestrator


def test_main_window_has_all_7_views_and_navigation(
    qapp: QApplication,
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    confirmation_gate: ConfirmationGate,
) -> None:
    window, _orch = _build_window(
        panda_config=panda_config,
        db_manager=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        action_deps=action_deps,
        confirmation_gate=confirmation_gate,
    )
    try:
        from panda.gui.views.knowledge_view import KnowledgeView

        assert window.nav_list.count() == 8
        assert window.stack.count() == 8
        expected_types = [
            StatusView,
            AppsView,
            SitesView,
            RoutinesView,
            KnowledgeView,
            HistoryView,
            VoiceAISettingsView,
            PreferencesView,
        ]
        for idx, view_cls in enumerate(expected_types):
            window.nav_list.setCurrentRow(idx)
            qapp.processEvents()
            assert isinstance(window.stack.currentWidget(), view_cls)
    finally:
        window.force_quit = True
        window.shutdown()
        window.close()
        qapp.processEvents()


def test_apps_view_crud_shell_rejection_and_discovery_sync(
    qapp: QApplication,
    apps_repo: AppsRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = AppsView(apps_repo)
    try:
        # Reject shell interpreter
        view.name_input.setText("Prompt")
        view.exe_input.setText(r"C:\Windows\System32\cmd.exe")
        assert view.save_app() is False
        assert "interpretadores" in view.feedback_label.text().lower()
        assert apps_repo.list_all() == []

        # Create manual app
        view.name_input.setText("Spotify")
        view.exe_input.setText(r"C:\Apps\Spotify.exe")
        view.aliases_input.setText("musica, player")
        view.args_input.setText("--minimized")
        assert view.save_app() is True
        assert view.table.rowCount() == 1
        saved = apps_repo.get_by_name_or_alias("musica")
        assert saved is not None
        assert saved.launch_args == ["--minimized"]

        # Update selected app
        view.table.selectRow(0)
        qapp.processEvents()
        view.aliases_input.setText("musica, spot")
        assert view.save_app() is True
        updated = apps_repo.get_by_id(saved.id)
        assert updated is not None and updated.aliases == ["musica", "spot"]

        # Delete selected app
        from PySide6.QtWidgets import QMessageBox

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_a, **_kw: QMessageBox.StandardButton.Yes,
        )
        assert view.delete_selected() is True
        assert view.table.rowCount() == 0
        assert apps_repo.list_all() == []

        # Mocked AppDiscoveryService sync in background thread
        class _FakeDiscovery:
            def sync_to_repo(self, repo: AppsRepo) -> list[RegisteredApp]:
                return [
                    repo.upsert_discovered(
                        name="Visual Studio Code",
                        executable_path=r"C:\Apps\Code.exe",
                        aliases=["vscode"],
                    )
                ]

        monkeypatch.setattr("panda.gui.views.apps_view.AppDiscoveryService", _FakeDiscovery)
        view.discover_button.click()
        _pump_until(qapp, lambda: view._scan_thread is None and view.discover_button.isEnabled())
        assert view.table.rowCount() == 1
        assert "1 aplicativo" in view.feedback_label.text()
    finally:
        view.shutdown()
        view.close()
        qapp.processEvents()


def test_sites_routines_and_history_views(
    qapp: QApplication,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    core_registry: FunctionRegistry,
) -> None:
    # 1. SitesView CRUD + invalid URL rejection
    sites_view = SitesView(sites_repo)
    sites_view.name_input.setText("XSS")
    sites_view.url_input.setText("javascript:alert(1)")
    assert sites_view.save_site() is False
    assert sites_repo.list_all() == []

    sites_view.name_input.setText("GitHub")
    sites_view.url_input.setText("github.com")
    sites_view.aliases_input.setText("git, repo")
    assert sites_view.save_site() is True
    assert sites_view.table.rowCount() == 1
    assert sites_repo.get_by_name_or_alias("git").url == "https://github.com"

    sites_view.table.selectRow(0)
    qapp.processEvents()
    assert sites_view.delete_selected() is True
    assert sites_repo.list_all() == []
    sites_view.close()

    # 2. RoutinesView CRUD + FunctionRegistry step validation
    routines_view = RoutinesView(routines_repo, core_registry)
    idx = routines_view.action_combo.findData("get_datetime")
    assert idx >= 0
    routines_view.action_combo.setCurrentIndex(idx)

    # Invalid extra arg rejected by FunctionRegistry
    routines_view.step_args_input.setPlainText('{"unknown_arg": 123}')
    assert routines_view.add_step() is False
    assert "Passo inválido" in routines_view.feedback_label.text()

    # Valid step accepted and routine persisted
    routines_view.step_args_input.setPlainText('{"include_seconds": true}')
    assert routines_view.add_step() is True
    routines_view.name_input.setText("Rotina Hora")
    routines_view.triggers_input.setText("ver hora, que horas")
    assert routines_view.save_routine() is True
    assert routines_view.routines_table.rowCount() == 1
    saved_routine = routines_repo.get_by_name_or_trigger("ver hora")
    assert saved_routine is not None and saved_routine.steps[0].arguments == {"include_seconds": True}

    routines_view.routines_table.selectRow(0)
    qapp.processEvents()
    assert routines_view.delete_selected() is True
    assert routines_repo.list_all() == []
    routines_view.close()

    # 3. HistoryView filtering/refresh
    history_repo.record(
        CommandHistoryEntry(
            source="text",
            raw_input="Que horas são?",
            actions=[{"name": "get_datetime"}],
            status="success",
            assistant_response="Agora são 12:00.",
        )
    )
    history_repo.record(
        CommandHistoryEntry(
            source="voice",
            raw_input="Desligar",
            transcript="Desligar",
            status="cancelled",
            confirmation_state="rejected",
            assistant_response="Cancelado.",
        )
    )
    hist_view = HistoryView(history_repo)
    assert hist_view.table.rowCount() == 2

    hist_view.search_input.setText("horas")
    _pump_until(qapp, lambda: hist_view.table.rowCount() == 1, timeout_s=1.0)
    assert hist_view.table.rowCount() == 1

    hist_view.search_input.clear()
    cancelled_idx = hist_view.status_combo.findData("cancelled")
    hist_view.status_combo.setCurrentIndex(cancelled_idx)
    qapp.processEvents()
    assert hist_view.table.rowCount() == 1
    hist_view.close()


def test_history_displays_reasoning_attempts(qapp, history_repo):
    metric = dict(model="gemma4:e4b", task="chat", reason="simples", think=False,
                  input_tokens=180, output_tokens=0, elapsed_ms=233)
    history_repo.record(CommandHistoryEntry(raw_input="Teste", reasoning_metrics=[
        metric, dict(metric, reason="repetição", think=True, output_tokens=32),
    ]))
    view = HistoryView(history_repo)
    try:
        view.table.selectRow(0)
        qapp.processEvents()
        detail = view.detail_text.toPlainText()
        for expected in ("Chamada 1/2", "Chamada 2/2", "gemma4:e4b", "Rápido", "Estendido",
                         "repetição", "180/0", "180/32", "233 ms"):
            assert expected in detail
    finally:
        view.close()


def test_settings_and_preferences_views_persist_and_reload_orchestrator(
    qapp: QApplication,
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    confirmation_gate: ConfirmationGate,
) -> None:
    window, orchestrator = _build_window(
        panda_config=panda_config,
        db_manager=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        action_deps=action_deps,
        confirmation_gate=confirmation_gate,
    )
    try:
        # VoiceAISettingsView
        voice_view = window.voice_ai_settings_view
        emitted_hotkeys: list[str] = []
        voice_view.hotkey_changed.connect(emitted_hotkeys.append)

        voice_view.ollama_model_input.setText("llama3.1:8b")
        voice_view.ollama_timeout_spin.setValue(45.0)
        voice_view.tts_backend_combo.setCurrentText("none")
        voice_view.hotkey_input.setText("Ctrl+Shift+F12")
        assert voice_view.save_settings() is True

        assert emitted_hotkeys == ["Ctrl+Shift+F12"]
        assert orchestrator.config.ollama_model == "llama3.1:8b"
        assert orchestrator.config.ollama_timeout_s == 45.0
        assert orchestrator.config.tts_backend == "none"
        assert orchestrator.config.global_hotkey == "Ctrl+Shift+F12"
        assert settings_repo.get("ollama_model") == "llama3.1:8b"

        # PreferencesView
        prefs_view = window.preferences_view
        prefs_view.browser_combo.setCurrentText("firefox")
        prefs_view.search_engine_combo.setCurrentText("duckduckgo")
        prefs_view.music_service_combo.setCurrentText("local")
        prefs_view.dir_input.setText(r"C:\MinhasMusicas")
        prefs_view.add_dir_button.click()
        assert prefs_view.save_preferences() is True

        prefs = settings_repo.get_preferences()
        assert prefs["default_browser"] == "firefox"
        assert prefs["default_search_engine"] == "duckduckgo"
        assert prefs["default_music_service"] == "local"
        assert prefs["local_music_dirs"] == [r"C:\MinhasMusicas"]
    finally:
        window.force_quit = True
        window.shutdown()
        window.close()
        qapp.processEvents()


def test_status_view_states_confirmation_and_clarification_via_worker(
    qapp: QApplication,
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    confirmation_gate: ConfirmationGate,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "panda.actions.system.subprocess.run",
        lambda *_args, **_kwargs: type("P", (), {"returncode": 0})(),
    )

    turn_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_msg = body["messages"][-1]["content"]
        turn_calls.append(user_msg)
        if len(turn_calls) == 1:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "kind": "clarification",
                                "question": "Reiniciar agora ou em 30s?",
                                "options": ["Agora", "Em 30s"],
                                "missing_slots": ["delay_seconds"],
                            },
                            ensure_ascii=False,
                        ),
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "restart_computer",
                                "arguments": {"delay_seconds": 0},
                            }
                        }
                    ],
                }
            },
        )

    window, _orch = _build_window(
        panda_config=panda_config,
        db_manager=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        action_deps=action_deps,
        confirmation_gate=confirmation_gate,
        ollama_handler=handler,
    )
    try:
        # Verify all 8 AssistantState labels
        for state in AssistantState:
            window.status_view.set_state(state)
            expected_label, _color = STATE_LABELS_PTBR[state.value]
            assert window.status_view.state_badge.text() == expected_label

        # Submit ambiguous command -> AWAITING_CLARIFICATION card shown
        window.status_view.command_input.setText("Reinicia aí")
        window.status_view.send_button.click()
        _pump_until(
            qapp,
            lambda: not window.worker.is_busy()
            and window.status_view.state_badge.text() == "Aguardando Esclarecimento",
        )
        assert not window.status_view.clarification_card.isHidden()
        assert window.status_view.clarification_question_label.text() == "Reiniciar agora ou em 30s?"

        # Reply via clarification input -> triggers destructive restart -> AWAITING_CONFIRMATION card
        window.status_view.clarification_input.setText("Agora")
        window.status_view.clarification_send_button.click()
        _pump_until(
            qapp,
            lambda: not window.worker.is_busy()
            and window.status_view.state_badge.text() == "Aguardando Confirmação",
        )
        assert not window.status_view.confirmation_card.isHidden()
        assert window.status_view.clarification_card.isHidden()

        # A delayed click from a previous request must leave the current card usable.
        prompt = window.status_view.confirmation_prompt_label.text()
        replies = []
        window.worker.result_ready.connect(replies.append)
        window.submit_confirmation("token-antigo", True)
        _pump_until(qapp, lambda: bool(replies) and window.status_view.confirm_button.isEnabled()
                    and not window.worker.is_busy())
        assert replies[-1].status == "awaiting_confirmation"
        assert not window.status_view.confirmation_card.isHidden()
        assert window.status_view.confirmation_prompt_label.text() == prompt

        # Click "Confirmar" -> executes restart_computer -> Pronto (IDLE)
        window.status_view.confirm_button.click()
        _pump_until(
            qapp,
            lambda: not window.worker.is_busy()
            and window.status_view.state_badge.text() == "Pronto",
        )
        assert window.status_view.confirmation_card.isHidden()
        assert "Reiniciando o computador" in window.status_view.response_display.toPlainText()
        assert window.history_view.table.rowCount() >= 1
    finally:
        window.force_quit = True
        window.shutdown()
        window.close()
        qapp.processEvents()
