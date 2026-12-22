"""Testes unitários do efeito sonoro de abertura do microfone."""

from __future__ import annotations

import io
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

from panda.audio.chime import build_listen_chime_wav, play_listen_chime
from panda.config import OVERRIDABLE_SETTING_KEYS, PandaConfig
from panda.core.orchestrator import FollowupCapture, QuestionCapture, PromptFollowupCapture


def test_build_listen_chime_wav_is_valid_pcm16() -> None:
    wav_bytes = build_listen_chime_wav()
    assert wav_bytes.startswith(b"RIFF")
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 24000
        duration_s = wf.getnframes() / wf.getframerate()
        assert 0.45 <= duration_s <= 0.50
    assert build_listen_chime_wav() is wav_bytes


def test_play_listen_chime_respects_enabled_and_silent_mode() -> None:
    calls: list[bytes] = []
    assert play_listen_chime(enabled=False, silent_mode=False, player=calls.append) is False
    assert play_listen_chime(enabled=True, silent_mode=True, player=calls.append) is False
    assert calls == []

    assert play_listen_chime(enabled=True, silent_mode=False, player=calls.append) is True
    assert len(calls) == 1
    assert calls[0].startswith(b"RIFF")


def test_play_listen_chime_swallows_player_errors() -> None:
    def boom(_wav: bytes) -> None:
        raise RuntimeError("audio device busy")

    assert play_listen_chime(enabled=True, silent_mode=False, player=boom) is False


def test_config_exposes_listen_chime_enabled() -> None:
    assert "listen_chime_enabled" in OVERRIDABLE_SETTING_KEYS
    cfg = PandaConfig()
    assert cfg.listen_chime_enabled is True


def test_chime_at_capture_ready_once_per_turn(tmp_path):
    from panda.__main__ import build_orchestrator

    service, db = build_orchestrator(data_dir=tmp_path, silent_mode=True)
    mic = service.audio_capture = Mock()
    service._custom_stt = True
    events = []

    def capture(**kwargs):
        events.append("ready")
        mic.on_capture_ready()
        events.append("speech")
        if mic.on_speech_start:
            mic.on_speech_start()
        mic.cancel_event.set()

    mic.capture_utterance.side_effect = capture
    try:
        with patch("panda.core.orchestrator.play_listen_chime",
                   side_effect=lambda **kw: events.append("sound")):
            for turn in (None, FollowupCapture(), QuestionCapture(), PromptFollowupCapture()):
                events.clear()
                service.process_voice_once(speak=False, followup=turn)
                assert events == ["ready", "sound", "speech"]
                assert mic.on_capture_ready is None
    finally:
        db.close()


def test_combined_wake_command_acknowledged_once():
    from panda.gui.main_window import MainWindow

    service = Mock(conversation_active=False, silent_mode=False)
    view = SimpleNamespace(orchestrator=service, worker=Mock(), _is_shut_down=False,
                           _followup_request=None)
    view.worker.is_busy.return_value = False
    MainWindow._submit_wake_command(view, "que horas são")
    service.notify_listening.assert_called_once()
    view.worker.submit_text.assert_called_once()


def test_default_win_play_uses_snd_memory_without_snd_async() -> None:
    import sys
    import threading
    import winsound
    from panda.audio.chime import _default_win_play

    if sys.platform != "win32":
        return

    called = threading.Event()
    recorded: list[int] = []

    def fake_play(_wav: bytes, flags: int) -> None:
        recorded.append(flags)
        called.set()

    with patch.object(winsound, "PlaySound", side_effect=fake_play):
        _default_win_play(build_listen_chime_wav())
        assert called.wait(timeout=2.0)

    assert recorded == [winsound.SND_MEMORY]
    assert not (recorded[0] & winsound.SND_ASYNC)
