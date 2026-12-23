"""Configuração central e recarga dinâmica do Panda."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

logger = logging.getLogger("panda.config")

OVERRIDABLE_SETTING_KEYS: tuple[str, ...] = (
    "followup_enabled",
    "followup_timeout_s",
    "followup_question_timeout_s",
    "proactivity_level",
    "farewell_ends_session",
    "followup_countdown_ring",
    "interrupt_by_avatar",
    "interrupt_by_hotkey",
    "followup_context", "followup_wait_s", "followup_limit",
    "conversation_timeout_s",
    "conversation_temporary",
    "conversation_roots",
    "knowledge_base_enabled",
    "focus_grace_seconds",
    "focus_nudge_cooldown_s",
    "focus_visual_check_enabled",
    "focus_auto_close_enabled",
    "focus_allowed_apps",
    "ollama_base_url",
    "ollama_model",
    "ollama_timeout_s",
    "ollama_task_models",
    "ollama_thinking",
    "vram_profile",
    "ollama_num_gpu",
    "ollama_num_ctx",
    "ollama_keep_alive",
    "ollama_auto_start",
    "whisper_model",
    "whisper_device",
    "whisper_compute_type",
    "whisper_language",
    "whisper_idle_unload_s",
    "wake_word_force_cpu",
    "piper_executable",
    "piper_voice_model",
    "kokoro_model_path",
    "kokoro_voices_path",
    "kokoro_voice",
    "kokoro_speed",
    "qwen3_python_path",
    "qwen3_model_id",
    "qwen3_voice_instruct",
    "qwen3_ref_audio",
    "qwen3_ref_text",
    "qwen3_cache_enabled",
    "qwen3_idle_unload_s",
    "qwen3_device",
    "tts_backend",
    "floating_avatar_enabled",
    "avatar_floating_enabled",
    "avatar_contextual_animations",
    "speech_bubbles_enabled",
    "start_minimized_to_avatar",
    "confirm_close_app",
    "spotify_client_id",
    "spotify_redirect_uri",
    "audio_input_device",
    "audio_sample_rate",
    "audio_max_seconds",
    "audio_silence_timeout_s",
    "listen_chime_enabled",
    "global_hotkey",
    "mute_hotkey",
    "emergency_stop_hotkey",
    "autonomy_level",
    "wake_word_enabled",
    "wake_words",
    "wake_word_whisper_model",
    "context_window_turns",
    "max_reasoning_steps",
    "confirmation_ttl_seconds",
    "focus_allowed_apps",
)


def resolve_vram_profile(profile: str) -> dict[str, Any]:
    """Mapeia o perfil de GPU/VRAM selecionado para os ajustes correspondentes."""
    key = (profile or "balanced").strip().casefold()
    if key == "auto":
        return {"vram_profile": "auto", "ollama_num_gpu": -1, "whisper_device": "cpu"}
    if key == "gpu_max":
        return {
            "vram_profile": "gpu_max",
            "ollama_num_gpu": -1,
            "whisper_device": "auto",
            "whisper_compute_type": "auto",
            "wake_word_force_cpu": True,
        }
    if key == "cpu_only":
        return {
            "vram_profile": "cpu_only",
            "ollama_num_gpu": 0,
            "whisper_device": "cpu",
            "whisper_compute_type": "int8",
            "wake_word_force_cpu": True,
        }
    return {
        "vram_profile": "balanced",
        "ollama_num_gpu": 20,
        "whisper_device": "cpu",
        "whisper_compute_type": "int8",
        "wake_word_force_cpu": True,
    }


THINKING_TASKS = ("chat", "plan", "writing", "vision", "research")
ThinkingMode = Literal["auto", "always", "never"]


def default_data_dir() -> Path:
    """Resolve o diretório padrão de dados do usuário."""
    env_dir = os.environ.get("PANDA_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()

    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "Panda"

    return Path.home() / "AppData" / "Local" / "Panda"


class PandaConfig(BaseModel):
    """Configuração validada do assistente Panda."""

    model_config = ConfigDict(validate_assignment=True)

    data_dir: Path = Field(default_factory=default_data_dir)
    db_path: Path = Field(default=None)  # type: ignore[assignment]

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "gemma4:e4b"
    ollama_timeout_s: float = Field(default=30.0, gt=0)
    ollama_task_models: dict[str, str] = Field(default_factory=dict)
    ollama_thinking: dict[str, ThinkingMode] = Field(
        default_factory=lambda: dict.fromkeys(THINKING_TASKS, "auto")
    )
    vram_profile: Literal["balanced", "gpu_max", "cpu_only", "auto", "custom"] = "auto"
    ollama_num_gpu: int = Field(default=-1, ge=-1, le=200)
    ollama_num_ctx: int = Field(default=16384, ge=2048, le=65536)
    ollama_keep_alive: str = "30s"
    ollama_auto_start: bool = True

    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_language: str = "pt"
    whisper_idle_unload_s: int = Field(default=180, ge=0, le=3600)
    wake_word_force_cpu: bool = True

    piper_executable: Path | None = None
    piper_voice_model: Path | None = None
    kokoro_model_path: Path | None = None
    kokoro_voices_path: Path | None = None
    kokoro_voice: str = "Pipoca Original"
    kokoro_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    qwen3_python_path: Path | None = None
    qwen3_model_id: str = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
    qwen3_voice_instruct: str = (
        "A cheerful, expressive young Brazilian woman speaking native Brazilian Portuguese "
        "with a natural Brazilian accent, warm and crisp voice, lively and slightly playful "
        "tone, clear diction, no foreign accent."
    )
    qwen3_ref_audio: Path | None = None
    qwen3_ref_text: str = ""
    qwen3_cache_enabled: bool = True
    qwen3_idle_unload_s: int = Field(default=120, ge=0, le=3600)
    qwen3_device: Literal["auto", "cuda:0", "cpu"] = "auto"
    tts_backend: Literal["auto", "qwen3", "kokoro", "piper", "sapi", "none"] = "auto"

    floating_avatar_enabled: bool = True
    avatar_floating_enabled: bool = True
    avatar_contextual_animations: bool = True
    speech_bubbles_enabled: bool = True
    start_minimized_to_avatar: bool = False
    confirm_close_app: bool = False

    spotify_client_id: str = ""
    spotify_redirect_uri: str = "http://127.0.0.1:8888/callback"

    audio_input_device: int | str | None = None
    audio_sample_rate: int = Field(default=16000, gt=0)
    audio_max_seconds: float = Field(default=12.0, gt=0)
    audio_silence_timeout_s: float = Field(default=1.0, gt=0)
    listen_chime_enabled: bool = True

    global_hotkey: str = "Ctrl+Alt+Space"
    mute_hotkey: str = "Ctrl+Alt+M"
    emergency_stop_hotkey: str = "Ctrl+Alt+Escape"
    autonomy_level: Literal[0, 1, 2, 3] = 2
    wake_word_enabled: bool = False
    wake_words: str = "panda, ei panda, ok panda"
    wake_word_whisper_model: str = "small"
    context_window_turns: int = Field(default=8, ge=1)
    max_reasoning_steps: int = Field(default=4, ge=1, le=6)
    conversation_timeout_s: int = Field(default=60, ge=10, le=600)
    followup_enabled: bool = True
    followup_timeout_s: float = Field(default=5.0, ge=1.0, le=30.0)
    followup_question_timeout_s: float = Field(default=10.0, ge=2.0, le=60.0)
    proactivity_level: Literal["discreta", "equilibrada", "proativa"] = "equilibrada"
    farewell_ends_session: bool = True
    followup_countdown_ring: bool = True
    interrupt_by_avatar: bool = True
    interrupt_by_hotkey: bool = True
    followup_context: bool = True
    followup_wait_s: int = Field(default=10, ge=2, le=30)
    followup_limit: int = Field(default=5, ge=1, le=10)
    conversation_temporary: bool = True
    conversation_roots: list[Path] = Field(default_factory=list)
    knowledge_base_enabled: bool = False
    focus_grace_seconds: int = Field(default=15, ge=0, le=300)
    focus_nudge_cooldown_s: int = Field(default=75, ge=5, le=600)
    focus_visual_check_enabled: bool = True
    focus_auto_close_enabled: bool = False
    focus_allowed_apps: list[str] = Field(
        default_factory=lambda: ["code.exe", "ruby.exe", "notepad.exe", "obsidian.exe"]
    )
    confirmation_ttl_seconds: int = Field(default=60, ge=1)

    @field_validator("ollama_thinking", mode="before")
    @classmethod
    def _migrate_thinking_modes(cls, value: Any) -> Any:
        """Preserve explicit choices saved by the previous checkbox UI."""
        if not isinstance(value, dict):
            return value
        modes = dict.fromkeys(THINKING_TASKS, "auto")
        for key, mode in value.items():
            if isinstance(mode, bool):
                mode = "always" if mode else "never"
            modes[key] = mode
        return modes

    @model_validator(mode="before")
    @classmethod
    def _populate_paths(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        updated = dict(data)
        raw_data_dir = updated.get("data_dir")
        resolved_data_dir = Path(raw_data_dir).expanduser() if raw_data_dir else default_data_dir()
        updated["data_dir"] = resolved_data_dir

        raw_db_path = updated.get("db_path")
        if raw_db_path is None or raw_db_path == "":
            updated["db_path"] = resolved_data_dir / "panda.db"
        else:
            updated["db_path"] = Path(raw_db_path).expanduser()
        return updated

    @field_validator(
        "piper_executable",
        "piper_voice_model",
        "kokoro_model_path",
        "kokoro_voices_path",
        "qwen3_python_path",
        "qwen3_ref_audio",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none_path(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return Path(stripped).expanduser() if stripped else None
        return value

    @field_validator("audio_input_device", mode="before")
    @classmethod
    def _empty_str_to_none_device(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("ollama_base_url")
    @classmethod
    def _normalize_ollama_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
            raise ValueError("ollama_base_url deve iniciar com http:// ou https://")
        return cleaned

    @field_validator(
        "ollama_model",
        "whisper_model",
        "whisper_device",
        "whisper_compute_type",
        "whisper_language",
        "global_hotkey",
        "mute_hotkey",
        "wake_word_whisper_model",
    )
    @classmethod
    def _non_empty_string(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Campo de configuração textual não pode ser vazio.")
        return cleaned


def load_effective_config(base_config: PandaConfig, settings_repo: Any) -> PandaConfig:
    """Combina a configuração base com overrides persistidos em SettingsRepo de forma segura."""
    if settings_repo is None:
        return base_config.model_copy(deep=True)

    try:
        stored = settings_repo.get_all()
    except Exception as exc:
        logger.warning("Falha ao ler configurações persistidas: %s", exc)
        return base_config.model_copy(deep=True)

    if not isinstance(stored, dict):
        return base_config.model_copy(deep=True)

    base_data = base_config.model_dump()
    candidate_data = dict(base_data)
    nullable_keys = {"piper_executable", "piper_voice_model", "audio_input_device"}

    for key in OVERRIDABLE_SETTING_KEYS:
        if key not in stored:
            continue
        value = stored[key]
        if value is None and key not in nullable_keys:
            continue
        candidate_data[key] = value

    try:
        return PandaConfig.model_validate(candidate_data)
    except ValidationError as exc:
        logger.warning("Configuração persistida contém valores inválidos; aplicando fallback por campo: %s", exc)

    safe_data = dict(base_data)
    for key in OVERRIDABLE_SETTING_KEYS:
        if key not in stored:
            continue
        value = stored[key]
        if value is None and key not in nullable_keys:
            continue
        probe = dict(safe_data)
        probe[key] = value
        try:
            validated = PandaConfig.model_validate(probe)
            safe_data[key] = getattr(validated, key)
        except ValidationError:
            logger.warning("Ignorando configuração persistida inválida para '%s': %r", key, value)

    return PandaConfig.model_validate(safe_data)
