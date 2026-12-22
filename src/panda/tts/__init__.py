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
from panda.tts.qwen3_tts import Qwen3TTSEngine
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

    if backend == "qwen3":
        kokoro_fb = KokoroTTSEngine(
            model_path=config.kokoro_model_path,
            voices_path=config.kokoro_voices_path,
            data_dir=config.data_dir,
            voice=config.kokoro_voice,
            speed=config.kokoro_speed,
        )
        fallback: TextToSpeechEngine
        if kokoro_fb.is_available():
            fallback = kokoro_fb
        elif WindowsSapiTTSEngine.is_available():
            fallback = WindowsSapiTTSEngine()
        else:
            fallback = NullTTSEngine()
        return Qwen3TTSEngine(
            python_path=getattr(config, "qwen3_python_path", None),
            model_id=getattr(config, "qwen3_model_id", "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"),
            voice_instruct=getattr(config, "qwen3_voice_instruct", ""),
            ref_audio=getattr(config, "qwen3_ref_audio", None),
            ref_text=getattr(config, "qwen3_ref_text", ""),
            device=getattr(config, "qwen3_device", "auto"),
            data_dir=config.data_dir,
            cache_enabled=bool(getattr(config, "qwen3_cache_enabled", True)),
            idle_unload_s=int(getattr(config, "qwen3_idle_unload_s", 120)),
            fallback_engine=fallback,
        )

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
    "Qwen3TTSEngine",
    "TTSResult",
    "TTSUnavailableError",
    "TextToSpeechEngine",
    "WindowsSapiTTSEngine",
    "create_tts_engine",
]
