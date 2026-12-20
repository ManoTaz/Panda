"""Tests for Kokoro TTS engine, config integration, and FloatingAvatarWidget."""

from __future__ import annotations

import os
import wave
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from panda.__main__ import build_orchestrator
from panda.config import PandaConfig
from panda.core.orchestrator import AssistantState, PipelineResult
from panda.gui.floating_avatar import FloatingAvatarWidget
from panda.gui.main_window import MainWindow
from panda.tts import KokoroTTSEngine, NullTTSEngine, create_tts_engine
from panda.tts.kokoro_tts import default_kokoro_models_dir, resolve_kokoro_paths


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


class _FakeKokoro:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, float, str]] = []

    def create(self, text: str, voice: str, speed: float, lang: str) -> tuple[np.ndarray, int]:
        self.calls.append((text, voice, speed, lang))
        samples = np.linspace(-0.5, 0.5, 2400, dtype=np.float32)
        return samples, 24000


def test_pipoca_default_blends_and_processes_audio(tmp_path: Path) -> None:
    assert PandaConfig.model_fields["kokoro_voice"].default == "Pipoca Original"

    class Mixer(_FakeKokoro):
        def get_voice_style(self, name: str) -> np.ndarray:
            return np.array({"pf_dora": [1, 0], "af_bella": [0, 1]}[name])

    fake = Mixer()
    frames = []

    def player(path: Path) -> None:
        with wave.open(str(path)) as audio:
            frames.append(audio.getnframes())

    engine = KokoroTTSEngine(
        model_path=Path(__file__), voices_path=Path(__file__), data_dir=tmp_path,
        kokoro_factory=lambda *_: fake, player=player,
    )
    engine.speak("Opa! Me chamou?")
    assert [call[0] for call in fake.calls] == ["Opa!", "Me chamou?"]
    for _, style, speed, lang in fake.calls:
        np.testing.assert_allclose(style, [0.71, 0.29])
        assert speed == pytest.approx(0.89)
        assert lang == "pt-br"
    assert 3720 < frames[0] < 3720 + 4800
    assert not list(tmp_path.glob("*.wav"))


def test_kokoro_resolve_and_speak(tmp_path: Path) -> None:
    models_dir = default_kokoro_models_dir(tmp_path)
    models_dir.mkdir(parents=True, exist_ok=True)
    model_file = models_dir / "kokoro-v1.0.int8.onnx"
    voices_file = models_dir / "voices-v1.0.bin"
    model_file.write_bytes(b"fake-onnx")
    voices_file.write_bytes(b"fake-voices")

    rm, rv = resolve_kokoro_paths(None, None, data_dir=tmp_path)
    assert rm == model_file
    assert rv == voices_file

    fake = _FakeKokoro()
    played_durations: list[int] = []

    def _fake_player(wav_path: Path) -> None:
        with wave.open(str(wav_path), "rb") as wf:
            played_durations.append(wf.getnframes())

    engine = KokoroTTSEngine(
        data_dir=tmp_path,
        voice="pf_dora",
        speed=1.1,
        player=_fake_player,
        kokoro_factory=lambda m, v: fake,
    )
    assert engine.is_available() is True

    result = engine.speak("Olá, mundo!")
    assert result.spoken is True
    assert result.backend == "kokoro"
    assert result.duration_ms >= 90
    assert played_durations == [2400]
    assert fake.calls == [("Olá, mundo!", "pf_dora", 1.1, "pt-br")]


def test_create_tts_engine_kokoro_backend(tmp_path: Path) -> None:
    cfg = PandaConfig(
        data_dir=tmp_path,
        tts_backend="kokoro",
        kokoro_voice="pm_alex",
        kokoro_speed=1.2,
    )
    engine = create_tts_engine(cfg)
    assert isinstance(engine, KokoroTTSEngine)
    assert engine.voice == "pm_alex"
    assert engine.speed == pytest.approx(1.2)


def test_floating_avatar_and_bubble_confirmation(tmp_path: Path) -> None:
    _ensure_qapp()
    avatar = FloatingAvatarWidget()
    avatar.show()
    avatar.set_state(AssistantState.LISTENING)

    # Normal reply shows bubble
    avatar.apply_result(
        PipelineResult(
            state=AssistantState.IDLE,
            status="success",
            message="Abrindo Google.",
        )
    )
    assert avatar.bubble.isVisible() is True
    assert avatar.bubble.message_label.text() == "Abrindo Google."
    assert avatar.bubble.confirm_button.isVisible() is False

    # Confirmation request shows Confirmar / Cancelar buttons and emits signal
    captured: list[tuple[str, bool]] = []
    avatar.confirmation_responded.connect(lambda tok, ok: captured.append((tok, ok)))

    avatar.apply_result(
        PipelineResult(
            state=AssistantState.AWAITING_CONFIRMATION,
            status="awaiting_confirmation",
            message="Deseja desligar o computador?",
            confirmation_token="tok-123",
        )
    )
    assert avatar.bubble.confirm_button.isVisible() is True
    assert avatar.bubble.cancel_button.isVisible() is True
    avatar.bubble.confirm_button.click()
    assert captured == [("tok-123", True)]
    assert avatar.bubble.isVisible() is False

    avatar.hide_with_bubble()
    avatar.close()
    QApplication.processEvents()


def test_voice_ai_view_persists_kokoro_and_avatar_settings(tmp_path: Path) -> None:
    _ensure_qapp()
    orch, db = build_orchestrator(data_dir=tmp_path)
    orch.tts_engine = NullTTSEngine()
    avatar = FloatingAvatarWidget()
    win = MainWindow(orch, floating_avatar=avatar, minimize_to_tray=False)

    try:
        view = win.voice_ai_settings_view
        view.tts_backend_combo.setCurrentText("kokoro")
        view.kokoro_voice_combo.setCurrentText("pm_alex")
        view.kokoro_speed_spin.setValue(1.15)
        view.silence_spin.setValue(1.5)
        view.floating_avatar_checkbox.setChecked(False)
        view.speech_bubbles_checkbox.setChecked(False)
        view.start_minimized_checkbox.setChecked(True)

        assert view.save_settings() is True
        assert orch.config.tts_backend == "kokoro"
        assert orch.config.kokoro_voice == "pm_alex"
        assert orch.config.kokoro_speed == pytest.approx(1.15)
        assert orch.config.audio_silence_timeout_s == pytest.approx(1.5)
        engine = orch.tts_engine
        orch.reload_settings()
        assert orch.tts_engine is engine
        orch.settings_repo.set("kokoro_speed", 1.2)
        orch.reload_settings()
        assert orch.tts_engine is not engine
        assert orch.config.floating_avatar_enabled is False
        assert orch.config.speech_bubbles_enabled is False
        assert orch.config.start_minimized_to_avatar is True
        assert avatar.isVisible() is False
    finally:
        win.force_quit = True
        win.shutdown()
        win.close()
        db.close()
        QApplication.processEvents()
