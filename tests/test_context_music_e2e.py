"""End-to-end tests for contextual music preferences, pronoun resolution, and clarification."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from mutagen.id3 import ID3, TIT2, TPE1

from panda.actions.registration import register_all_actions
from panda.ai.ollama_client import OllamaInterpreter
from panda.audio.capture import BufferCapture
from panda.config import PandaConfig
from panda.core.orchestrator import AssistantState, PandaOrchestrator
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.registry.security import ConfirmationGate
from panda.services.audio_backend import AudioControlBackend, AudioSessionNotFoundError, MediaKey
from panda.services.music_service import LocalMusicService, SpotifyDesktopService
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.stt.faster_whisper_stt import MockSTTEngine
from panda.tts.base import NullTTSEngine


class _MockAudioBackend(AudioControlBackend):
    def __init__(self) -> None:
        self.master_vol = 50
        self.app_volumes: dict[str, int] = {"spotify": 60, "local": 60}

    def get_master_volume(self) -> int:
        return self.master_vol

    def set_master_volume(self, level: int) -> int:
        self.master_vol = max(0, min(100, level))
        return self.master_vol

    def set_master_mute(self, mute: bool) -> bool:
        return bool(mute)

    def set_app_volume(self, app_name: str, level: int, *, aliases=()) -> int:
        key = app_name.lower()
        if key not in self.app_volumes:
            raise AudioSessionNotFoundError(f"Sessão '{app_name}' não encontrada.")
        self.app_volumes[key] = max(0, min(100, level))
        return self.app_volumes[key]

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


def test_e2e_music_preference_context_resolution_and_clarification(
    tmp_path: Path,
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
    music_dir = tmp_path / "LocalMusic"
    music_dir.mkdir()
    mp3_path = music_dir / "everlong.mp3"
    mp3_path.write_bytes((b"\xff\xfb\x90\x00" + (b"\x00" * 413)) * 3)
    tags = ID3()
    tags.add(TIT2(encoding=3, text="Everlong"))
    tags.add(TPE1(encoding=3, text="Foo Fighters"))
    tags.save(mp3_path)

    mock_audio = _MockAudioBackend()
    launched_spotify_cmds: list[list[str]] = []
    opened_spotify_uris: list[str] = []
    action_deps.audio_backend = mock_audio
    action_deps.local_music_service = LocalMusicService(settings_repo, mixer=_FakeMixer())
    action_deps.spotify_service = SpotifyDesktopService(
        apps_repo=apps_repo,
        launcher=lambda cmd: launched_spotify_cmds.append(list(cmd)),
        uri_opener=lambda uri: opened_spotify_uris.append(uri),
    )

    register_all_actions(registry, action_deps)

    # Default preference is spotify
    assert settings_repo.get_preferences()["default_music_service"] == "spotify"

    captured_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        turn = len(captured_requests)
        user_msg = body["messages"][-1]["content"]

        if turn == 1:
            # "Coloca Everlong pra tocar aí" -> play_music(query="Everlong") without service arg
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "play_music", "arguments": {"query": "Everlong"}}}
                        ],
                    }
                },
            )
        if turn == 2:
            # "Aumenta o volume dele" -> AI resolves "dele" using recent_entities["last_app"] == "spotify"
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "set_app_volume",
                                    "arguments": {"app_name": "spotify", "level": 85},
                                }
                            }
                        ],
                    }
                },
            )
        if turn == 3:
            # Ambiguous request -> ClarificationRequired
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "kind": "clarification",
                                "question": "Para qual nível de volume você deseja ajustar?",
                                "options": ["50%", "80%"],
                                "missing_slots": ["level"],
                            },
                            ensure_ascii=False,
                        ),
                    }
                },
            )
        if turn == 4:
            # Clarification answer -> executes set_volume
            assert "50%" in user_msg
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "set_volume", "arguments": {"level": 50}}}
                        ],
                    }
                },
            )
        # Turn 5: after preference switched to local
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "play_music", "arguments": {"query": "Everlong"}}}
                    ],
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
        interpreter=OllamaInterpreter(transport=httpx.MockTransport(handler)),
        audio_capture=BufferCapture(),
        stt_engine=MockSTTEngine(),
        tts_engine=NullTTSEngine(),
    )

    # 1. Implicit default_music_service="spotify"
    r1 = orchestrator.process_text("Coloca Everlong pra tocar aí")
    assert r1.status == "success"
    assert r1.actions_executed == ["play_music"]
    assert (
        opened_spotify_uris == ["spotify:search:Everlong"]
        or any("spotify:search:Everlong" in cmd for cmd in launched_spotify_cmds)
    )
    assert orchestrator.context_window.get_entities()["last_app"] == "spotify"
    assert orchestrator.context_window.get_entities()["last_music_query"] == "Everlong"
    assert "default_music_service): spotify" in captured_requests[0]["messages"][0]["content"]
    music_tools = {t["function"]["name"] for t in captured_requests[0]["tools"]}
    assert "play_music" in music_tools and "set_app_volume" not in music_tools

    # 2. Contextual pronoun resolution ("Aumenta o volume dele")
    r2 = orchestrator.process_text("Aumenta o volume dele")
    assert r2.status == "success"
    assert r2.actions_executed == ["set_app_volume"]
    assert mock_audio.app_volumes["spotify"] == 85
    volume_tools = {t["function"]["name"] for t in captured_requests[1]["tools"]}
    assert "set_app_volume" in volume_tools and "play_music" not in volume_tools
    assert '"last_app": "spotify"' in captured_requests[1]["messages"][0]["content"]

    # 3. Ambiguous command -> ClarificationRequired -> user answer -> execution
    r3 = orchestrator.process_text("Ajusta o volume")
    assert r3.state == AssistantState.AWAITING_CLARIFICATION
    assert r3.status == "awaiting_clarification"

    r4 = orchestrator.process_text("50%")
    assert r4.state == AssistantState.IDLE
    assert r4.status == "success"
    assert mock_audio.master_vol == 50

    # 4. Switch preference to "local" + set local_music_dirs -> same command now plays local MP3
    settings_repo.set_many(
        {
            "default_music_service": "local",
            "local_music_dirs": [str(music_dir)],
        }
    )
    orchestrator.reload_settings()

    r5 = orchestrator.process_text("Coloca Everlong pra tocar aí")
    assert r5.status == "success"
    assert "Tocando música local: Everlong" in r5.message
    assert orchestrator.context_window.get_entities()["last_app"] == "local"
    assert "default_music_service): local" in captured_requests[4]["messages"][0]["content"]
