"""Black-box unit tests for Windows audio, media keys, LocalMusicService, and SpotifyDesktopService."""

from __future__ import annotations

import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from mutagen.id3 import ID3, TIT2, TPE1

from panda.actions.audio_media import register_audio_media_actions
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.services.audio_backend import (
    AudioControlBackend,
    AudioSessionNotFoundError,
    CtypesCoreAudioBackend,
    MediaKey,
    PycawAudioBackend,
    create_audio_backend,
)
from panda.services.music_service import LocalMusicService, SpotifyDesktopService


class _MockAudioBackend(AudioControlBackend):
    def __init__(self, master_vol: int = 50) -> None:
        self.master_vol = master_vol
        self.master_muted = False
        self.app_volumes: dict[str, int] = {"spotify": 80}
        self.app_mutes: dict[str, bool] = {}
        self.last_aliases: tuple[str, ...] = ()
        self.sent_media_keys: list[MediaKey] = []

    def get_master_volume(self) -> int:
        return self.master_vol

    def set_master_volume(self, level: int) -> int:
        self.master_vol = max(0, min(100, level))
        return self.master_vol

    def set_master_mute(self, mute: bool) -> bool:
        self.master_muted = bool(mute)
        return self.master_muted

    def set_app_volume(self, app_name: str, level: int, *, aliases=()) -> int:
        self.last_aliases = tuple(aliases)
        key = app_name.lower()
        if key not in self.app_volumes and not any(a.lower() in self.app_volumes for a in aliases):
            raise AudioSessionNotFoundError(f"Sessão '{app_name}' não encontrada.")
        self.app_volumes[key] = max(0, min(100, level))
        return self.app_volumes[key]

    def set_app_mute(self, app_name: str, mute: bool, *, aliases=()) -> bool:
        self.last_aliases = tuple(aliases)
        key = app_name.lower()
        if key not in self.app_volumes and not any(a.lower() in self.app_volumes for a in aliases):
            raise AudioSessionNotFoundError(f"Sessão '{app_name}' não encontrada.")
        self.app_mutes[key] = bool(mute)
        return self.app_mutes[key]

    def send_media_key(self, command: MediaKey) -> None:
        self.sent_media_keys.append(command)


class _FakeMixerMusic:
    def __init__(self) -> None:
        self.loaded: list[str] = []
        self.events: list[str] = []

    def load(self, path: str) -> None:
        self.loaded.append(path)

    def play(self) -> None:
        self.events.append("play")

    def pause(self) -> None:
        self.events.append("pause")

    def unpause(self) -> None:
        self.events.append("unpause")

    def stop(self) -> None:
        self.events.append("stop")


class _FakeMixer:
    def __init__(self) -> None:
        self.initialized = False
        self.music = _FakeMixerMusic()

    def get_init(self) -> bool:
        return self.initialized

    def init(self) -> None:
        self.initialized = True


def _write_temp_mp3_and_wav(music_dir: Path) -> tuple[Path, Path]:
    music_dir.mkdir(parents=True, exist_ok=True)
    mp3_path = music_dir / "track_01.mp3"
    mpeg_frame = b"\xff\xfb\x90\x00" + (b"\x00" * 413)
    mp3_path.write_bytes(mpeg_frame * 3)
    tags = ID3()
    tags.add(TIT2(encoding=3, text="Everlong"))
    tags.add(TPE1(encoding=3, text="Foo Fighters"))
    tags.save(mp3_path)

    wav_path = music_dir / "Acústica_Suave.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)
    return mp3_path, wav_path


def test_audio_backend_fallback_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PycawAudioBackend, "is_available", staticmethod(lambda: False))
    backend = create_audio_backend()
    assert isinstance(backend, CtypesCoreAudioBackend)

    monkeypatch.setattr(PycawAudioBackend, "is_available", staticmethod(lambda: True))
    backend2 = create_audio_backend()
    assert isinstance(backend2, PycawAudioBackend)


def test_volume_and_app_volume_actions(
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
) -> None:
    mock_backend = _MockAudioBackend(master_vol=40)
    action_deps.audio_backend = mock_backend
    action_deps.local_music_service = LocalMusicService(action_deps.settings_repo, mixer=_FakeMixer())
    action_deps.spotify_service = SpotifyDesktopService(
        apps_repo=action_deps.apps_repo,
        uri_opener=lambda _u: None,
    )
    register_audio_media_actions(registry, action_deps)

    assert registry.get("set_volume").handler(
        registry.validate_call("set_volume", {"level": 75})[1]
    ).data["level"] == 75
    assert registry.get("change_volume").handler(
        registry.validate_call("change_volume", {"delta": 15})[1]
    ).data["level"] == 90
    assert registry.get("mute_volume").handler(
        registry.validate_call("mute_volume", {"mute": True})[1]
    ).data["muted"] is True
    assert mock_backend.master_muted is True

    app_vol_res = registry.get("set_app_volume").handler(
        registry.validate_call("set_app_volume", {"app_name": "Spotify", "level": 35})[1]
    )
    assert app_vol_res.success is True
    assert app_vol_res.context_updates == {"last_app": "Spotify"}
    assert mock_backend.app_volumes["spotify"] == 35

    app_mute_res = registry.get("mute_app").handler(
        registry.validate_call("mute_app", {"app_name": "Spotify", "mute": True})[1]
    )
    assert app_mute_res.success is True
    assert mock_backend.app_mutes["spotify"] is True

    missing_res = registry.get("set_app_volume").handler(
        registry.validate_call("set_app_volume", {"app_name": "Inexistente", "level": 50})[1]
    )
    assert missing_res.success is False
    assert missing_res.error_code == "audio_session_not_found"


def test_local_music_mutagen_scan_media_control_routing_and_spotify_uri(
    tmp_path: Path,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
) -> None:
    music_dir = tmp_path / "Musicas"
    mp3_path, wav_path = _write_temp_mp3_and_wav(music_dir)

    action_deps.settings_repo.set_many(
        {
            "default_music_service": "local",
            "local_music_dirs": [str(music_dir)],
        }
    )

    mock_backend = _MockAudioBackend()
    fake_mixer = _FakeMixer()
    local_svc = LocalMusicService(action_deps.settings_repo, mixer=fake_mixer)

    launched_spotify_cmds: list[list[str]] = []
    opened_spotify_uris: list[str] = []
    spotify_svc = SpotifyDesktopService(
        apps_repo=action_deps.apps_repo,
        launcher=lambda cmd: launched_spotify_cmds.append(cmd),
        uri_opener=lambda uri: opened_spotify_uris.append(uri),
    )

    action_deps.audio_backend = mock_backend
    action_deps.local_music_service = local_svc
    action_deps.spotify_service = spotify_svc
    register_audio_media_actions(registry, action_deps)

    # 1. Media control when LocalMusicService is NOT active falls back to SendInput media keys
    mc_spec = registry.get("media_control")
    mc_res1 = mc_spec.handler(registry.validate_call("media_control", {"command": "next"})[1])
    assert mc_res1.success is True
    assert mc_res1.data["target"] == "system_media_key"
    assert mock_backend.sent_media_keys == ["next"]

    # 2. play_music without service uses default_music_service="local" and reads ID3 tags via mutagen
    play_spec = registry.get("play_music")
    play_res = play_spec.handler(registry.validate_call("play_music", {"query": "Everlong"})[1])
    assert play_res.success is True
    assert play_res.data["service"] == "local"
    assert play_res.data["title"] == "Everlong"
    assert play_res.data["artist"] == "Foo Fighters"
    assert Path(play_res.data["path"]) == mp3_path.resolve()
    assert play_res.context_updates == {"last_app": "local", "last_music_query": "Everlong"}
    assert fake_mixer.music.events == ["play"]

    # 3. Now LocalMusicService IS active -> media_control routes to local playback before SendInput
    pause_res = mc_spec.handler(registry.validate_call("media_control", {"command": "pause"})[1])
    assert pause_res.success is True
    assert pause_res.data["service"] == "local"
    assert pause_res.data["state"] == "paused"
    assert mock_backend.sent_media_keys == ["next"]  # unchanged!

    next_res = mc_spec.handler(registry.validate_call("media_control", {"command": "next"})[1])
    assert next_res.success is True
    assert next_res.data["service"] == "local"
    assert Path(fake_mixer.music.loaded[-1]) == wav_path.resolve()

    # 4. Switch preference to spotify -> play_music launches safe spotify:search:... URI
    action_deps.settings_repo.set("default_music_service", "spotify")
    fake_spotify_exe = tmp_path / "Spotify.exe"
    fake_spotify_exe.write_bytes(b"MZ")
    from panda.storage.models import RegisteredApp

    action_deps.apps_repo.add_or_update(
        RegisteredApp(name="Spotify", executable_path=str(fake_spotify_exe))
    )

    spot_res = play_spec.handler(
        registry.validate_call("play_music", {"query": "Foo Fighters Everlong"})[1]
    )
    assert spot_res.success is True
    assert spot_res.data["service"] == "spotify"
    assert spot_res.data["uri"] == "spotify:search:Foo%20Fighters%20Everlong"
    assert launched_spotify_cmds == [
        [str(fake_spotify_exe), "spotify:search:Foo%20Fighters%20Everlong"]
    ]

    # Direct track URI validation
    uri, is_direct = SpotifyDesktopService.build_uri("https://open.spotify.com/track/5UWwZ5lm5PKu6eKsHAGxOk")
    assert uri == "spotify:track:5UWwZ5lm5PKu6eKsHAGxOk"
    assert is_direct is True
