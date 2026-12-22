"""Integration tests across CLI/GUI bootstrap, actions, SQLite WAL, and orchestrator."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from mutagen.id3 import ID3, TIT2, TPE1
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from panda.__main__ import build_orchestrator, main as cli_main
from panda.actions.registration import register_all_actions
from panda.ai.ollama_client import OllamaInterpreter
from panda.audio.capture import BufferCapture
from panda.config import PandaConfig
from panda.core.orchestrator import AssistantState, PandaOrchestrator
from panda.gui.main_window import MainWindow
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.registry.security import ConfirmationGate
from panda.services.audio_backend import AudioControlBackend, MediaKey
from panda.services.music_service import LocalMusicService, SpotifyDesktopService
from panda.storage.database import DatabaseManager
from panda.storage.models import Routine, RoutineStep
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.stt.faster_whisper_stt import MockSTTEngine
from panda.tts.base import NullTTSEngine


class _FakeAudioBackend(AudioControlBackend):
    def __init__(self) -> None:
        self.volume = 50
        self.muted = False

    def get_master_volume(self) -> int:
        return self.volume

    def set_master_volume(self, level: int) -> int:
        self.volume = max(0, min(100, level))
        return self.volume

    def set_master_mute(self, mute: bool) -> bool:
        self.muted = bool(mute)
        return self.muted

    def set_app_volume(self, app_name: str, level: int, *, aliases=()) -> int:
        return level

    def set_app_mute(self, app_name: str, mute: bool, *, aliases=()) -> bool:
        return bool(mute)

    def send_media_key(self, command: MediaKey) -> None:
        pass


class _FakeMixerMusic:
    def load(self, _path: str) -> None:
        pass

    def play(self) -> None:
        pass


class _FakeMixer:
    def __init__(self) -> None:
        self.music = _FakeMixerMusic()

    def get_init(self) -> bool:
        return True

    def init(self) -> None:
        pass


@pytest.fixture
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_build_orchestrator_registers_all_actions_and_cli_gui_bootstrap(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "panda_runtime"
    orchestrator, db = build_orchestrator(data_dir=data_dir, silent_mode=True)
    try:
        specs = orchestrator.registry.list_specs()
        assert len(specs) == 71
        assert {s.category for s in specs} == {
            "core",
            "apps",
            "internet",
            "windows",
            "system",
            "audio",
            "routines",
            "inspection",
            "documents",
            "memory",
            "ui_universal",
            "focus",
            "reminders",
        }
        assert db.applied_migrations() == [1, 2, 3, 4, 5]
    finally:
        db.close()

    # Boot full `python -m panda --gui --data-dir ...` headless and exit cleanly
    monkeypatch.setattr(
        "panda.gui.hotkey.GlobalHotkeyManager._get_user32",
        staticmethod(lambda: None),
    )
    # Schedule only after bootstrap so startup cannot consume the quit event.
    run_loop = QApplication.exec

    def run_briefly():
        QTimer.singleShot(50, lambda: qapp.exit(0))
        return run_loop()

    monkeypatch.setattr(QApplication, "exec", staticmethod(run_briefly))
    exit_code = cli_main(["--gui", "--data-dir", str(data_dir)])
    assert exit_code == 0


def test_full_e2e_voice_routine_music_security_gui_and_wal_persistence(
    qapp: QApplication,
    tmp_path: Path,
    sample_wav_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "full_data"
    cfg = PandaConfig(data_dir=data_dir, db_path=data_dir / "panda.db")

    music_dir = tmp_path / "Tracks"
    music_dir.mkdir()
    mp3_path = music_dir / "everlong.mp3"
    mp3_path.write_bytes((b"\xff\xfb\x90\x00" + (b"\x00" * 413)) * 3)
    tags = ID3()
    tags.add(TIT2(encoding=3, text="Everlong"))
    tags.add(TPE1(encoding=3, text="Foo Fighters"))
    tags.save(mp3_path)

    monkeypatch.setattr(
        "panda.actions.system.subprocess.run",
        lambda *_a, **_kw: type("P", (), {"returncode": 0})(),
    )

    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        settings_repo = SettingsRepo(db)
        apps_repo = AppsRepo(db)
        sites_repo = SitesRepo(db)
        routines_repo = RoutinesRepo(db)
        history_repo = HistoryRepo(db)
        registry = FunctionRegistry()
        gate = ConfirmationGate(ttl_seconds=60)

        fake_audio = _FakeAudioBackend()
        deps = ActionDependencies(
            config=cfg,
            db=db,
            settings_repo=settings_repo,
            apps_repo=apps_repo,
            sites_repo=sites_repo,
            routines_repo=routines_repo,
            history_repo=history_repo,
            registry=registry,
            confirmation_gate=gate,
            audio_backend=fake_audio,
            local_music_service=LocalMusicService(settings_repo, mixer=_FakeMixer()),
            spotify_service=SpotifyDesktopService(
                apps_repo=apps_repo,
                launcher=lambda _c: None,
                uri_opener=lambda _u: None,
            ),
        )
        register_all_actions(registry, deps)
        assert len(registry) == 71

        # Persist preference + multi-step routine with destructive step
        settings_repo.set_many(
            {
                "default_music_service": "local",
                "local_music_dirs": [str(music_dir)],
            }
        )
        routines_repo.add_or_update(
            Routine(
                name="Encerrar Sessão",
                trigger_phrases=["encerrar sessão"],
                steps=[
                    RoutineStep(action_name="set_volume", arguments={"level": 25}),
                    RoutineStep(action_name="shutdown_computer", arguments={"delay_seconds": 0}),
                ],
                enabled=True,
            )
        )

        audio_cap = BufferCapture()
        audio_cap.push(sample_wav_bytes)
        audio_cap.push(sample_wav_bytes)
        stt = MockSTTEngine(["Coloca Everlong pra tocar aí", "Encerrar sessão"])

        def ollama_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            text = body["messages"][-1]["content"]
            if "Everlong" in text:
                call = {"function": {"name": "play_music", "arguments": {"query": "Everlong"}}}
            else:
                call = {
                    "function": {
                        "name": "run_routine",
                        "arguments": {"routine_name": "encerrar sessão"},
                    }
                }
            return httpx.Response(
                200,
                json={"message": {"role": "assistant", "content": "", "tool_calls": [call]}},
            )

        orchestrator = PandaOrchestrator(
            config=cfg,
            db=db,
            settings_repo=settings_repo,
            apps_repo=apps_repo,
            sites_repo=sites_repo,
            routines_repo=routines_repo,
            history_repo=history_repo,
            registry=registry,
            confirmation_gate=gate,
            interpreter=OllamaInterpreter(transport=httpx.MockTransport(ollama_handler)),
            audio_capture=audio_cap,
            stt_engine=stt,
            tts_engine=NullTTSEngine(),
        )

        window = MainWindow(orchestrator, minimize_to_tray=False)
        try:
            # Voice turn 1: play local music using persisted preference
            res1 = orchestrator.process_voice_once(speak=True)
            assert res1.status == "success"
            assert "Everlong" in res1.message
            window.status_view.apply_result(res1)

            # Voice turn 2: routine executes set_volume(25), pauses at shutdown_computer
            res2 = orchestrator.process_voice_once(speak=True)
            assert res2.state == AssistantState.AWAITING_CONFIRMATION
            assert fake_audio.volume == 25
            window.status_view.apply_result(res2)
            assert not window.status_view.confirmation_card.isHidden()

            # Approve pending destructive step
            res3 = orchestrator.process_text("sim")
            assert res3.status == "success"
            assert res3.actions_executed == [
                "run_routine",
                "set_volume",
                "shutdown_computer",
            ]
            window.status_view.apply_result(res3)
            window.history_view.refresh()
            assert window.history_view.table.rowCount() == 2
        finally:
            window.force_quit = True
            window.shutdown()
            window.close()
            qapp.processEvents()
    finally:
        db.close()

    # Re-open SQLite WAL database and verify persisted history & settings
    reopened = DatabaseManager(cfg.db_path)
    reopened.initialize()
    try:
        entries = HistoryRepo(reopened).list_recent()
        assert len(entries) == 2
        assert entries[0].confirmation_state == "approved"
        assert entries[1].transcript == "Coloca Everlong pra tocar aí"
        assert SettingsRepo(reopened).get_preferences()["default_music_service"] == "local"
    finally:
        reopened.close()
