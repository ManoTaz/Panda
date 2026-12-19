"""Text-to-Speech abstractions, backends, and factory."""

from __future__ import annotations

from typing import TYPE_CHECKING

from panda.tts.base import (
    NullTTSEngine,
    TTSResult,
    TTSUnavailableError,
    TextToSpeechEngine,
)
from panda.tts.kokoro_tts import KokoroTTSEngine
from panda.tts.piper_tts import PiperTTSEngine
from panda.tts.sapi_tts import WindowsSapiTTSEngine

if TYPE_CHECKING:
    from panda.config import PandaConfig


def create_tts_engine(config: PandaConfig) -> TextToSpeechEngine:
    """Select and instantiate the TTS engine based on `config.tts_backend`.

    When `tts_backend == "auto"`, selects `kokoro` -> `piper` -> `sapi` -> `null`.
    """
    backend = (config.tts_backend or "auto").lower()

    if backend == "none":
        return NullTTSEngine()

    if backend == "kokoro":
        return KokoroTTSEngine(
            model_path=config.kokoro_model_path,
            voices_path=config.kokoro_voices_path,
            data_dir=config.data_dir,
            voice=config.kokoro_voice,
            speed=config.kokoro_speed,
        )

    if backend == "piper":
        return PiperTTSEngine(
            executable=config.piper_executable,
            voice_model=config.piper_voice_model,
            data_dir=config.data_dir,
        )

    if backend == "sapi":
        return WindowsSapiTTSEngine()

    # Auto selection: Kokoro -> Piper -> Windows SAPI -> NullTTSEngine
    kokoro = KokoroTTSEngine(
        model_path=config.kokoro_model_path,
        voices_path=config.kokoro_voices_path,
        data_dir=config.data_dir,
        voice=config.kokoro_voice,
        speed=config.kokoro_speed,
    )
    if kokoro.is_available():
        return kokoro

    piper = PiperTTSEngine(
        executable=config.piper_executable,
        voice_model=config.piper_voice_model,
        data_dir=config.data_dir,
    )
    if piper.is_available():
        return piper

    if WindowsSapiTTSEngine.is_available():
        return WindowsSapiTTSEngine()

    return NullTTSEngine()


__all__ = [
    "KokoroTTSEngine",
    "NullTTSEngine",
    "PiperTTSEngine",
    "TTSResult",
    "TTSUnavailableError",
    "TextToSpeechEngine",
    "WindowsSapiTTSEngine",
    "create_tts_engine",
]
