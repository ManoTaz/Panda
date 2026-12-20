"""End-to-end orchestrator state machine for Panda."""

from __future__ import annotations

import logging
import threading
from functools import wraps
import time
from collections import deque
from enum import Enum
from typing import Any, Callable

from pydantic import BaseModel, Field

from panda.ai.base import (
    ClarificationRequired,
    CommandInterpreter,
    DirectReply,
    ExecuteActions,
    InterpretationContext,
    InterpretationError,
)
from panda.ai.ollama_client import OllamaInterpreter
from panda.ai.tool_catalog_runtime import interpret_dynamic
from panda.vision import VisionSession
from panda.audio.base import AudioCaptureBackend, AudioCaptureError
from panda.audio.capture import create_audio_capture
from panda.audio.wake_word import normalize_phrase
from panda.config import PandaConfig, load_effective_config
from panda.core.context import ContextWindow
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import (
    ActionDependencies,
    ActionNotFoundError,
    ActionSpec,
    ActionValidationError,
    ToolCall,
)
from panda.registry.security import ConfirmationGate, PendingConfirmation
from panda.storage.database import DatabaseManager
from panda.storage.models import CommandHistoryEntry
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.stt.base import SpeechToTextEngine, STTUnavailableError
from panda.stt.faster_whisper_stt import FasterWhisperSTT, create_stt_engine
from panda.tts import create_tts_engine
from panda.tts.base import TextToSpeechEngine

logger = logging.getLogger("panda.core.orchestrator")


class AssistantState(str, Enum):
    """Explicit lifecycle states for the assistant pipeline."""

    IDLE = "idle"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    INTERPRETING = "interpreting"
    VISION = "vision"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    AWAITING_CLARIFICATION = "awaiting_clarification"
    EXECUTING = "executing"
    RESPONDING = "responding"


class PipelineResult(BaseModel):
    """Structured result returned by PandaOrchestrator to CLI and GUI callers."""

    state: AssistantState
    status: str
    transcript: str | None = None
    message: str
    confirmation_token: str | None = None
    confirmation_prompt: str | None = None
    clarification_question: str | None = None
    clarification_options: list[str] = Field(default_factory=list)
    retry_listening: bool = False
    error_message: str | None = None
    history_id: int | None = None
    actions_executed: list[str] = Field(default_factory=list)


class PendingClarification(BaseModel):
    """Tracks an unanswered clarification request waiting for the user's reply."""

    original_text: str
    question: str
    options: list[str] = Field(default_factory=list)
    missing_slots: list[str] = Field(default_factory=list)
    source: str = "text"
    history_id: int | None = None


MAX_EXECUTION_STEPS = 64
_PendingExecMeta = tuple[
    list[str],
    list[str],
    list[dict[str, Any]],
    float,
    str | None,
    list[str],
    int,
    dict[str, Any],
]


def _session_turn(method):
    """Bind in-flight work to one session, even if the GUI stops it mid-turn."""
    @wraps(method)
    def run(self, *args, **kwargs):
        if getattr(self._turn, "inside", False):
            return method(self, *args, **kwargs)
        self._turn.inside = True
        self._turn.session = self._session
        self._turn.private = self._session is not None and self._private_session
        try:
            result = method(self, *args, **kwargs)
            if self.conversation_active and result.status != "silence":
                self._last_activity = time.monotonic()
            return result
        finally:
            self._turn.inside = False
            self._turn.private = False
            self._turn.session = None
    return run


class PandaOrchestrator:
    """Coordinates audio capture, STT, AI interpretation, security gate, execution, history, and TTS."""

    MAX_EXECUTION_STEPS = MAX_EXECUTION_STEPS

    def __init__(
        self,
        config: PandaConfig,
        db: DatabaseManager,
        settings_repo: SettingsRepo,
        apps_repo: AppsRepo,
        sites_repo: SitesRepo,
        routines_repo: RoutinesRepo,
        history_repo: HistoryRepo,
        registry: FunctionRegistry,
        confirmation_gate: ConfirmationGate,
        interpreter: CommandInterpreter | None = None,
        audio_capture: AudioCaptureBackend | None = None,
        stt_engine: SpeechToTextEngine | None = None,
        tts_engine: TextToSpeechEngine | None = None,
        context_window: ContextWindow | None = None,
        state_listener: Callable[[AssistantState], None] | None = None,
        silent_mode: bool = False,
        action_deps: ActionDependencies | None = None,
    ) -> None:
        self._base_config = config.model_copy(deep=True)
        self.db = db
        self.settings_repo = settings_repo
        self.apps_repo = apps_repo
        self.sites_repo = sites_repo
        self.routines_repo = routines_repo
        self.history_repo = history_repo
        self.registry = registry
        self.confirmation_gate = confirmation_gate
        self._action_deps = action_deps

        self.config = load_effective_config(self._base_config, self.settings_repo)
        if self._action_deps is not None:
            self._action_deps.config = self.config
        self.confirmation_gate.ttl_seconds = self.config.confirmation_ttl_seconds

        self._custom_interpreter = interpreter is not None
        self._custom_audio = audio_capture is not None
        self._custom_stt = stt_engine is not None
        self._custom_tts = tts_engine is not None

        self.interpreter: CommandInterpreter = interpreter or OllamaInterpreter(
            base_url=self.config.ollama_base_url,
            model=self.config.ollama_model,
            timeout_s=self.config.ollama_timeout_s,
        )
        if audio_capture is not None:
            self.audio_capture: AudioCaptureBackend | None = audio_capture
        else:
            try:
                self.audio_capture = create_audio_capture(self.config)
            except AudioCaptureError:
                self.audio_capture = None

        self.stt_engine: SpeechToTextEngine = stt_engine or create_stt_engine(self.config)
        self.tts_engine: TextToSpeechEngine = tts_engine or create_tts_engine(self.config)
        self.context_window: ContextWindow = context_window or ContextWindow(
            max_turns=self.config.context_window_turns
        )

        self._session: threading.Event | None = None
        self._capture_cancel = threading.Event()
        self.vision_capture: Callable | None = None
        self._vision = VisionSession()
        self._turn = threading.local()
        self._private_session = False
        self._last_activity = 0.0
        self._state_listener = state_listener
        self._state: AssistantState = AssistantState.IDLE
        self.silent_mode: bool = bool(silent_mode)
        self._pending_clarification: PendingClarification | None = None
        self._pending_exec_meta: dict[str, _PendingExecMeta] = {}

    @property
    def conversation_active(self) -> bool:
        return self._session is not None

    def start_conversation(self) -> None:
        if self.conversation_active:
            return
        self.cancel_pending()
        self.context_window.clear()
        self._private_session = self.config.conversation_temporary
        self._last_activity = time.monotonic()
        self._session = threading.Event()

    def stop_conversation(self) -> None:
        self.cancel_vision()
        if self._session is None:
            return
        self._session.set()
        self._capture_cancel.set()
        self._session = None
        self.interrupt_speech()
        self.cancel_pending()
        self.context_window.clear()

    def cancel_vision(self) -> None:
        self._vision.clear()

    def expire_conversation(self) -> bool:
        if self.conversation_active and time.monotonic() - self._last_activity >= self.config.conversation_timeout_s:
            self.stop_conversation()
            return True
        return False

    def interrupt_speech(self) -> None:
        interrupt = getattr(self.tts_engine, "interrupt", None)
        if interrupt:
            interrupt()

    def interrupt_listening(self) -> bool:
        if self.conversation_active and self.state == AssistantState.LISTENING:
            self._capture_cancel.set()
            return True
        return False

    def _cancelled(self) -> bool:
        session = getattr(self._turn, "session", None)
        return session is not None and session.is_set()

    def _stopped(self) -> PipelineResult:
        self._set_state(AssistantState.IDLE)
        return PipelineResult(state=self.state, status="cancelled", message="Conversa encerrada.")

    def _record(self, entry: CommandHistoryEntry) -> int | None:
        if getattr(self._turn, "private", False) or self._cancelled():
            return None
        return self.history_repo.record(entry)

    @property
    def action_deps(self) -> ActionDependencies | None:
        return self._action_deps

    @property
    def state(self) -> AssistantState:
        return self._state

    @property
    def pending_clarification(self) -> PendingClarification | None:
        return self._pending_clarification

    def set_state_listener(self, listener: Callable[[AssistantState], None] | None) -> None:
        self._state_listener = listener

    def _set_state(self, new_state: AssistantState) -> None:
        self._state = new_state
        if self._state_listener is not None:
            try:
                self._state_listener(new_state)
            except Exception as exc:
                logger.warning("Erro no state_listener (%s): %s", new_state.value, exc)

    def set_silent_mode(self, enabled: bool) -> bool:
        self.silent_mode = bool(enabled)
        return self.silent_mode

    def toggle_silent_mode(self) -> bool:
        self.silent_mode = not self.silent_mode
        return self.silent_mode

    def close(self) -> None:
        """Release the HTTP pool after processing has stopped."""
        if not self._custom_interpreter and isinstance(self.interpreter, OllamaInterpreter):
            self.interpreter.close()

    def reload_settings(self) -> PandaConfig:
        """Reload dynamic settings from SQLite and update runtime adapters."""
        old_config = self.config
        new_config = load_effective_config(self._base_config, self.settings_repo)
        self.config = new_config
        if self._action_deps is not None:
            self._action_deps.config = new_config
        if old_config.conversation_roots != new_config.conversation_roots:
            self.context_window.clear()
        self.confirmation_gate.ttl_seconds = new_config.confirmation_ttl_seconds
        self.context_window.resize(new_config.context_window_turns)

        if isinstance(self.interpreter, OllamaInterpreter):
            if (self.interpreter.base_url != new_config.ollama_base_url.rstrip("/")
                    or self.interpreter.model != new_config.ollama_model):
                self.context_window.clear()
                self.cancel_vision()
            self.interpreter.base_url = new_config.ollama_base_url.rstrip("/")
            self.interpreter.model = new_config.ollama_model
            self.interpreter.timeout_s = new_config.ollama_timeout_s

        if isinstance(self.stt_engine, FasterWhisperSTT):
            model_changed = (
                self.stt_engine.model_size != new_config.whisper_model
                or self.stt_engine.device != new_config.whisper_device
                or self.stt_engine.compute_type != new_config.whisper_compute_type
            )
            if model_changed:
                self.stt_engine = create_stt_engine(new_config)
            else:
                self.stt_engine.language = new_config.whisper_language

        tts_changed = (
            new_config.tts_backend != old_config.tts_backend
            or new_config.piper_executable != old_config.piper_executable
            or new_config.piper_voice_model != old_config.piper_voice_model
            or new_config.kokoro_model_path != old_config.kokoro_model_path
            or new_config.kokoro_voices_path != old_config.kokoro_voices_path
            or new_config.kokoro_voice != old_config.kokoro_voice
            or new_config.kokoro_speed != old_config.kokoro_speed
        )
        # Keep explicit engines warm. Auto selection must discover newly installed voices.
        if tts_changed or (not self._custom_tts and new_config.tts_backend == "auto"):
            self.tts_engine = create_tts_engine(new_config)
            self._custom_tts = False

        if not self._custom_audio:
            try:
                self.audio_capture = create_audio_capture(new_config)
            except AudioCaptureError:
                pass

        return new_config

    def _speak_safely(self, text: str, *, speak: bool) -> None:
        if self._cancelled() or not speak or self.silent_mode or not text.strip():
            return
        try:
            self.tts_engine.speak(text)
        except Exception as exc:
            logger.warning("Falha não-fatal ao reproduzir TTS: %s", exc)

    def _build_interpretation_context(
        self,
        user_text: str,
        clarification_history: list[str] | None = None,
    ) -> InterpretationContext:
        preferences = self.settings_repo.get_preferences()

        available_apps: list[str] = []
        for app in self.apps_repo.list_all():
            if app.aliases:
                available_apps.append(f"{app.name} (apelidos: {', '.join(app.aliases)})")
            else:
                available_apps.append(app.name)

        available_sites: list[str] = []
        for site in self.sites_repo.list_all():
            if site.aliases:
                available_sites.append(f"{site.name} (apelidos: {', '.join(site.aliases)})")
            else:
                available_sites.append(site.name)

        available_routines: list[str] = []
        for routine in self.routines_repo.list_all(enabled_only=True):
            if routine.trigger_phrases:
                available_routines.append(
                    f"{routine.name} (gatilhos: {', '.join(routine.trigger_phrases)})"
                )
            else:
                available_routines.append(routine.name)

        return InterpretationContext(
            conversation_active=self.conversation_active,
            user_text=user_text,
            recent_turns=self.context_window.get_recent_turns(),
            preferences=preferences,
            available_apps=available_apps,
            available_sites=available_sites,
            available_routines=available_routines,
            recent_entities=self.context_window.get_entities(),
            clarification_history=list(clarification_history or []),
        )

    @_session_turn
    def process_voice_once(self, speak: bool = True, *, followup: threading.Event | None = None) -> PipelineResult:
        """Capture one spoken utterance, transcribe it, and run the text pipeline."""
        started_at = time.monotonic()

        if self.audio_capture is None:
            try:
                self.audio_capture = create_audio_capture(self.config)
            except AudioCaptureError as exc:
                msg = f"Captura de áudio indisponível: {exc}"
                history_id = self._record(
                    CommandHistoryEntry(
                        source="voice",
                        raw_input="",
                        status="execution_error",
                        assistant_response=msg,
                        error_message=str(exc),
                        duration_ms=int((time.monotonic() - started_at) * 1000),
                    )
                )
                self._set_state(AssistantState.IDLE)
                return PipelineResult(
                    state=AssistantState.IDLE,
                    status="execution_error",
                    message=msg,
                    error_message=str(exc),
                    history_id=history_id,
                )

        if self.expire_conversation() or self._cancelled():
            return self._stopped()
        if followup is None:
            self._capture_cancel.clear()
        elif followup.is_set():
            return PipelineResult(state=self.state, status="silence", message="")
        self._set_state(AssistantState.LISTENING)
        if not self._custom_stt and isinstance(self.stt_engine, FasterWhisperSTT):
            self.stt_engine.warm_up_local()
        try:
            limit = self.config.audio_max_seconds
            if followup is not None:
                limit = min(limit, 8.0)
            if self.conversation_active:
                left = self.config.conversation_timeout_s - (time.monotonic() - self._last_activity)
                limit = max(0.1, min(limit, left))
            if self._cancelled():
                return self._stopped()
            if hasattr(self.audio_capture, "cancel_event"):
                self.audio_capture.cancel_event = followup if followup is not None else (
                    self._capture_cancel if self._turn.session else None
                )
            audio = self.audio_capture.capture_utterance(
                max_seconds=limit,
                silence_timeout_s=self.config.audio_silence_timeout_s,
            )
        except Exception as exc:
            msg = f"Falha ao capturar áudio do microfone: {exc}"
            history_id = self._record(
                CommandHistoryEntry(
                    source="voice",
                    raw_input="",
                    status="execution_error",
                    assistant_response=msg,
                    error_message=str(exc),
                    duration_ms=int((time.monotonic() - started_at) * 1000),
                )
            )
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(msg, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="execution_error",
                message=msg,
                error_message=str(exc),
                history_id=history_id,
            )

        if self._cancelled():
            return self._stopped()
        if (followup if followup is not None else self._capture_cancel).is_set():
            self._set_state(AssistantState.IDLE)
            return PipelineResult(state=self.state, status="silence", message="")
        self._set_state(AssistantState.TRANSCRIBING)
        try:
            transcription = self.stt_engine.transcribe(audio)
        except STTUnavailableError as exc:
            msg = f"Reconhecimento de fala indisponível: {exc}"
            history_id = self._record(
                CommandHistoryEntry(
                    source="voice",
                    raw_input="",
                    status="execution_error",
                    assistant_response=msg,
                    error_message=str(exc),
                    duration_ms=int((time.monotonic() - started_at) * 1000),
                )
            )
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(msg, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="execution_error",
                message=msg,
                error_message=str(exc),
                history_id=history_id,
            )
        except Exception as exc:
            msg = f"Erro ao transcrever áudio: {exc}"
            history_id = self._record(
                CommandHistoryEntry(
                    source="voice",
                    raw_input="",
                    status="execution_error",
                    assistant_response=msg,
                    error_message=str(exc),
                    duration_ms=int((time.monotonic() - started_at) * 1000),
                )
            )
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(msg, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="execution_error",
                message=msg,
                error_message=str(exc),
                history_id=history_id,
            )

        if self._cancelled():
            return self._stopped()
        transcript = transcription.text.strip()
        if followup is not None and followup.is_set():
            self._set_state(AssistantState.IDLE)
            return PipelineResult(state=self.state, status="silence", message="")
        if not transcript and (self.conversation_active or followup is not None):
            if self.expire_conversation():
                return self._stopped()
            state = (AssistantState.AWAITING_CONFIRMATION if self.confirmation_gate.get_active()
                     else AssistantState.AWAITING_CLARIFICATION if self._pending_clarification
                     else AssistantState.IDLE)
            self._set_state(state)
            return PipelineResult(state=state, status="silence", message="")
        if not transcript:
            msg = "Não consegui entender ou ouvir nenhum comando. Pode repetir?"
            history_id = self._record(
                CommandHistoryEntry(
                    source="voice",
                    raw_input="",
                    transcript="",
                    status="reply",
                    assistant_response=msg,
                    duration_ms=int((time.monotonic() - started_at) * 1000),
                )
            )
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(msg, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="reply",
                transcript="",
                message=msg,
                retry_listening=True,
                history_id=history_id,
            )

        return self._process_text_internal(
            text=transcript,
            source="voice",
            speak=speak,
            transcript=transcript,
            started_at=started_at,
        )

    @_session_turn
    def process_text(
        self,
        text: str,
        source: str = "text",
        speak: bool = True,
    ) -> PipelineResult:
        """Process a user command or reply in text."""
        return self._process_text_internal(
            text=text,
            source=source,
            speak=speak,
            transcript=text if source == "voice" else None,
            started_at=time.monotonic(),
        )

    def _process_text_internal(
        self,
        *,
        text: str,
        source: str,
        speak: bool,
        transcript: str | None,
        started_at: float,
    ) -> PipelineResult:
        cleaned = text.strip()
        if not cleaned:
            msg = "Por favor, informe um comando."
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="validation_error",
                transcript=transcript,
                message=msg,
                error_message=msg,
            )

        mode = normalize_phrase(cleaned)
        for prefix in ("ei panda ", "ok panda ", "panda "):
            if mode.startswith(prefix):
                mode = mode.removeprefix(prefix)
                break
        if mode in {"modo conversa", "iniciar conversa", "ativar modo conversa", "ativa o modo conversa",
                    "ativar o modo conversa", "ative o modo conversa", "vamos conversar", "ativa modo conversa"}:
            self.start_conversation()
            msg = "Modo conversa ativo. Pode falar."
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(msg, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(state=self.state, status="reply", message=msg, transcript=transcript)
        if self.conversation_active and mode in {
            "encerrar conversa", "encerre a conversa", "encerrar a conversa", "encerrar modo conversa",
            "sair do modo conversa", "desativar modo conversa", "pode descansar", "obrigado panda", "obrigada panda",
        }:
            self.stop_conversation()
            return self._stopped()

        # 1. Handle expired confirmation if any
        expired = self.confirmation_gate.pop_expired()
        if expired is not None:
            self._pending_exec_meta.pop(expired.token, None)
            if expired.history_id is not None:
                self.history_repo.update_status(
                    expired.history_id,
                    status="cancelled",
                    confirmation_state="expired",
                    error_message="Confirmação expirada pelo tempo limite.",
                )
            if (
                self.confirmation_gate.is_affirmative_ptbr(cleaned)
                or self.confirmation_gate.is_negative_ptbr(cleaned)
            ):
                msg = (
                    f"A confirmação para '{expired.action_name}' expirou. "
                    "Repita o comando se ainda desejar executá-lo."
                )
                self._set_state(AssistantState.RESPONDING)
                self._speak_safely(msg, speak=speak)
                self._set_state(AssistantState.IDLE)
                return PipelineResult(
                    state=AssistantState.IDLE,
                    status="cancelled",
                    transcript=transcript,
                    message=msg,
                    history_id=expired.history_id,
                )

        # 2. Handle active pending confirmation
        active_pending = self.confirmation_gate.get_active()
        if active_pending is not None:
            if self.confirmation_gate.is_affirmative_ptbr(cleaned):
                return self.confirm_pending(active_pending.token, approved=True, speak=speak)
            if self.confirmation_gate.is_negative_ptbr(cleaned):
                return self.confirm_pending(active_pending.token, approved=False, speak=speak)

            # New explicit command supersedes the pending confirmation safely
            self.confirmation_gate.clear()
            self._pending_exec_meta.pop(active_pending.token, None)
            if active_pending.history_id is not None:
                self.history_repo.update_status(
                    active_pending.history_id,
                    status="cancelled",
                    confirmation_state="rejected",
                    error_message="Confirmação substituída por novo comando do usuário.",
                )

        # Visual data never enters the tool-enabled prompt or the history database.
        if self._pending_clarification is None:
            request = self._vision.route(mode, self.conversation_active)
            if request is not None:
                self._set_state(AssistantState.VISION)
                try:
                    answer = self._vision.run(
                        request, cleaned, self.interpreter, self.vision_capture,
                        self.conversation_active, self._cancelled,
                    )
                    if self._cancelled():
                        return self._stopped()
                    if answer is None:
                        return PipelineResult(state=AssistantState.IDLE, status="cancelled",
                                              message="Análise cancelada.", transcript=transcript)
                    self._set_state(AssistantState.RESPONDING)
                    self._speak_safely(answer.speech, speak=speak)
                    return PipelineResult(state=AssistantState.IDLE, status="reply",
                                          message=answer.message, transcript=transcript)
                finally:
                    self._set_state(AssistantState.IDLE)

        # 3. Handle pending clarification
        clarification_notes: list[str] = []
        raw_input_for_history = cleaned
        interpret_text = cleaned
        effective_source = source

        if self._pending_clarification is not None:
            pending_clar = self._pending_clarification
            self._pending_clarification = None
            clarification_notes.append(f"Comando original: {pending_clar.original_text}")
            clarification_notes.append(
                f"Pergunta: {pending_clar.question} | Resposta do usuário: {cleaned}"
            )
            interpret_text = (
                f"{pending_clar.original_text}\n"
                f"Pergunta: {pending_clar.question} | Resposta do usuário: {cleaned}"
            )
            raw_input_for_history = f"{pending_clar.original_text} -> {cleaned}"
            effective_source = pending_clar.source or source

        # 4. Interpret with AI
        self._set_state(AssistantState.INTERPRETING)
        ctx = self._build_interpretation_context(
            interpret_text,
            clarification_history=clarification_notes,
        )
        tools = self.registry.export_ollama_tools()
        if isinstance(self.interpreter, OllamaInterpreter) and not self.interpreter.is_local():
            if self.conversation_active:
                self.stop_conversation()
                return PipelineResult(state=self.state, status="cancelled",
                                      message="Escolha um modelo local no Ollama para conversar.")
            tools = [t for t in tools if self.registry.get(t["function"]["name"]).category != "inspection"]
        if self.conversation_active:
            tools = [t for t in tools if t["function"]["name"] != "get_system_info"]

        try:
            interpretation = interpret_dynamic(self.interpreter, ctx, tools, self._cancelled)
        except Exception as exc:
            interpretation = InterpretationError(
                code="interpreter_exception",
                message=f"Erro inesperado na interpretação do comando: {exc}",
            )

        if self._cancelled():
            return self._stopped()

        # 5. Branch on interpretation outcome
        if isinstance(interpretation, InterpretationError):
            history_id = self._record(
                CommandHistoryEntry(
                    source=effective_source,
                    raw_input=raw_input_for_history,
                    transcript=transcript,
                    status="ai_error",
                    assistant_response=interpretation.message,
                    error_message=f"{interpretation.code}: {interpretation.message}",
                    duration_ms=int((time.monotonic() - started_at) * 1000),
                )
            )
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(interpretation.message, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="ai_error",
                transcript=transcript,
                message=interpretation.message,
                error_message=interpretation.message,
                history_id=history_id,
            )

        if isinstance(interpretation, DirectReply):
            self.context_window.add_turn(
                user_text=raw_input_for_history,
                assistant_message=interpretation.message,
            )
            history_id = self._record(
                CommandHistoryEntry(
                    source=effective_source,
                    raw_input=raw_input_for_history,
                    transcript=transcript,
                    status="reply",
                    assistant_response=interpretation.message,
                    duration_ms=int((time.monotonic() - started_at) * 1000),
                )
            )
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(interpretation.message, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="reply",
                transcript=transcript,
                message=interpretation.message,
                retry_listening=normalize_phrase(interpretation.message).endswith(
                    ("pode repetir", "poderia repetir", "pode repetir por favor",
                     "pode repetir o comando", "pode falar de novo")
                ),
                history_id=history_id,
            )

        if isinstance(interpretation, ClarificationRequired):
            history_id = self._record(
                CommandHistoryEntry(
                    source=effective_source,
                    raw_input=raw_input_for_history,
                    transcript=transcript,
                    status="awaiting_clarification",
                    assistant_response=interpretation.question,
                    duration_ms=int((time.monotonic() - started_at) * 1000),
                )
            )
            self._pending_clarification = PendingClarification(
                original_text=raw_input_for_history,
                question=interpretation.question,
                options=list(interpretation.options),
                missing_slots=list(interpretation.missing_slots),
                source=effective_source,
                history_id=history_id,
            )
            self._set_state(AssistantState.AWAITING_CLARIFICATION)
            self._speak_safely(interpretation.question, speak=speak)
            return PipelineResult(
                state=AssistantState.AWAITING_CLARIFICATION,
                status="awaiting_clarification",
                transcript=transcript,
                message=interpretation.question,
                clarification_question=interpretation.question,
                clarification_options=list(interpretation.options),
                history_id=history_id,
            )

        # ExecuteActions
        if isinstance(interpretation, ExecuteActions):
            if not interpretation.calls:
                msg = interpretation.assistant_message or "Nenhuma ação selecionada."
                history_id = self._record(
                    CommandHistoryEntry(
                        source=effective_source,
                        raw_input=raw_input_for_history,
                        transcript=transcript,
                        status="validation_error",
                        assistant_response=msg,
                        error_message="Lista de chamadas vazia.",
                        duration_ms=int((time.monotonic() - started_at) * 1000),
                    )
                )
                self._set_state(AssistantState.IDLE)
                return PipelineResult(
                    state=AssistantState.IDLE,
                    status="validation_error",
                    transcript=transcript,
                    message=msg,
                    error_message="Lista de chamadas vazia.",
                    history_id=history_id,
                )

            try:
                validated_queue = self._validate_calls(interpretation.calls)
            except (ActionNotFoundError, ActionValidationError) as exc:
                msg = f"Não foi possível validar o comando: {exc}"
                history_id = self._record(
                    CommandHistoryEntry(
                        source=effective_source,
                        raw_input=raw_input_for_history,
                        transcript=transcript,
                        actions=[c.model_dump() for c in interpretation.calls],
                        status="validation_error",
                        assistant_response=msg,
                        error_message=str(exc),
                        duration_ms=int((time.monotonic() - started_at) * 1000),
                    )
                )
                self._set_state(AssistantState.RESPONDING)
                self._speak_safely(msg, speak=speak)
                self._set_state(AssistantState.IDLE)
                return PipelineResult(
                    state=AssistantState.IDLE,
                    status="validation_error",
                    transcript=transcript,
                    message=msg,
                    error_message=str(exc),
                    history_id=history_id,
                )

            return self._execute_queue(
                queue=validated_queue,
                raw_input=raw_input_for_history,
                transcript=transcript,
                source=effective_source,
                speak=speak,
                started_at=started_at,
            )

        # Defensive fallback
        msg = "Resultado de interpretação desconhecido."
        self._set_state(AssistantState.IDLE)
        return PipelineResult(
            state=AssistantState.IDLE,
            status="ai_error",
            transcript=transcript,
            message=msg,
            error_message=msg,
        )

    @_session_turn
    def confirm_pending(
        self,
        token: str,
        approved: bool,
        speak: bool = True,
    ) -> PipelineResult:
        """Approve or reject a pending confirmation identified by `token`."""
        expired = self.confirmation_gate.pop_expired()
        if expired is not None:
            self._pending_exec_meta.pop(expired.token, None)
            expired_msg = f"A confirmação para '{expired.action_name}' expirou."
            if expired.history_id is not None:
                self.history_repo.update_status(
                    expired.history_id,
                    status="cancelled",
                    confirmation_state="expired",
                    assistant_response=expired_msg,
                    error_message=expired_msg,
                )
            if expired.token == token:
                self._set_state(AssistantState.RESPONDING)
                self._speak_safely(expired_msg, speak=speak)
                self._set_state(AssistantState.IDLE)
                return PipelineResult(
                    state=AssistantState.IDLE,
                    status="cancelled",
                    message=expired_msg,
                    error_message=expired_msg,
                    history_id=expired.history_id,
                )

        pending = self.confirmation_gate.resolve(token, approved)
        if pending is None:
            active = self.confirmation_gate.get_active()
            if active is not None:
                self._set_state(AssistantState.AWAITING_CONFIRMATION)
                return PipelineResult(
                    state=AssistantState.AWAITING_CONFIRMATION,
                    status="awaiting_confirmation",
                    message=active.prompt,
                    confirmation_token=active.token,
                    confirmation_prompt=active.prompt,
                    history_id=active.history_id,
                )
            msg = "Nenhuma confirmação pendente encontrada ou token inválido/expirado."
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="cancelled",
                message=msg,
                error_message=msg,
            )

        meta = self._pending_exec_meta.pop(pending.token, None)
        if meta is not None:
            (
                executed_actions,
                messages,
                action_records,
                started_at,
                transcript,
                partial_errors,
                step_count,
                prior_entities,
            ) = meta
        else:
            (
                executed_actions,
                messages,
                action_records,
                started_at,
                transcript,
                partial_errors,
                step_count,
                prior_entities,
            ) = ([], [], [], time.monotonic(), None, [], 0, {})

        if not approved:
            msg = f"Ação '{pending.action_name}' cancelada."
            if pending.history_id is not None:
                self.history_repo.update_status(
                    pending.history_id,
                    status="cancelled",
                    confirmation_state="rejected",
                    assistant_response=msg,
                    duration_ms=int((time.monotonic() - started_at) * 1000),
                )
            else:
                pending.history_id = self._record(
                    CommandHistoryEntry(
                        source=pending.source,
                        raw_input=pending.raw_input,
                        transcript=transcript,
                        actions=[{"name": pending.action_name, "arguments": pending.arguments}],
                        status="cancelled",
                        confirmation_state="rejected",
                        assistant_response=msg,
                        duration_ms=int((time.monotonic() - started_at) * 1000),
                    )
                )
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(msg, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="cancelled",
                transcript=transcript,
                message=msg,
                history_id=pending.history_id,
                actions_executed=executed_actions,
            )

        # Approved: re-validate current call + remaining_calls and execute queue
        calls_to_run = [
            ToolCall(name=pending.action_name, arguments=pending.arguments),
            *pending.remaining_calls,
        ]
        try:
            validated_queue = self._validate_calls(calls_to_run)
        except (ActionNotFoundError, ActionValidationError) as exc:
            msg = f"Falha ao revalidar ação confirmada: {exc}"
            if pending.history_id is not None:
                self.history_repo.update_status(
                    pending.history_id,
                    status="validation_error",
                    confirmation_state="approved",
                    assistant_response=msg,
                    error_message=str(exc),
                )
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="validation_error",
                transcript=transcript,
                message=msg,
                error_message=str(exc),
                history_id=pending.history_id,
                actions_executed=executed_actions,
            )

        return self._execute_queue(
            queue=validated_queue,
            raw_input=pending.raw_input,
            transcript=transcript,
            source=pending.source,
            speak=speak,
            started_at=started_at,
            skip_first_confirmation=True,
            history_id=pending.history_id,
            confirmation_state="approved",
            executed_actions=executed_actions,
            messages=messages,
            action_records=action_records,
            partial_errors=partial_errors,
            step_count=step_count,
            prior_entities=prior_entities,
        )

    def cancel_pending(self) -> None:
        """Cancel any pending confirmation or clarification and return to IDLE."""
        active = self.confirmation_gate.get_active()
        pending = active or self.confirmation_gate.pop_expired()
        if pending is not None:
            self._pending_exec_meta.pop(pending.token, None)
            if pending.history_id is not None:
                self.history_repo.update_status(
                    pending.history_id,
                    status="cancelled",
                    confirmation_state="rejected" if active else "expired",
                    assistant_response=(
                        "Ação cancelada pelo usuário." if active else "A confirmação expirou."
                    ),
                )
        self.confirmation_gate.clear()

        if self._pending_clarification is not None:
            if self._pending_clarification.history_id is not None:
                self.history_repo.update_status(
                    self._pending_clarification.history_id,
                    status="cancelled",
                    assistant_response="Esclarecimento cancelado pelo usuário.",
                )
            self._pending_clarification = None

        self._set_state(AssistantState.IDLE)

    def _validate_calls(
        self,
        calls: list[ToolCall],
    ) -> deque[tuple[ActionSpec, BaseModel, ToolCall]]:
        queue: deque[tuple[ActionSpec, BaseModel, ToolCall]] = deque()
        for call in calls:
            spec, validated_args = self.registry.validate_call(call.name, call.arguments)
            if (spec.category == "inspection" and isinstance(self.interpreter, OllamaInterpreter)
                    and not self.interpreter.is_local()):
                raise ActionValidationError("As consultas ao computador exigem um modelo local.")
            queue.append((spec, validated_args, call))
        return queue

    @staticmethod
    def _format_confirmation_prompt(spec: ActionSpec, validated_args: BaseModel) -> str:
        if spec.name == "take_screenshot":
            return "Capturar todos os monitores e salvar um PNG na pasta Capturas do cofre?"
        args_dict = validated_args.model_dump()
        summary_items = [
            f"{k}={v!r}"
            for k, v in args_dict.items()
            if v is not None and v != "" and v != []
        ]
        args_hint = f" ({', '.join(summary_items)})" if summary_items else ""
        return (
            f"Você confirma a execução da ação '{spec.name}'{args_hint}? "
            "Responda 'sim' para confirmar ou 'não' para cancelar."
        )

    def _execute_queue(
        self,
        *,
        queue: deque[tuple[ActionSpec, BaseModel, ToolCall]],
        raw_input: str,
        transcript: str | None,
        source: str,
        speak: bool,
        started_at: float,
        skip_first_confirmation: bool = False,
        history_id: int | None = None,
        confirmation_state: str = "none",
        executed_actions: list[str] | None = None,
        messages: list[str] | None = None,
        action_records: list[dict[str, Any]] | None = None,
        partial_errors: list[str] | None = None,
        step_count: int = 0,
        prior_entities: dict[str, Any] | None = None,
    ) -> PipelineResult:
        exec_actions = list(executed_actions or [])
        collected_msgs = list(messages or [])
        records = list(action_records or [])
        errors = list(partial_errors or [])
        accumulated_entities = dict(prior_entities or {})

        inspections = []
        while queue:
            if self._cancelled():
                return self._stopped()
            spec, validated_args, tool_call = queue[0]

            needs_confirm = (
                not skip_first_confirmation
                and self.registry.needs_confirmation(spec, validated_args)
            )
            if spec.name == "close_app" and not self.config.confirm_close_app:
                needs_confirm = False

            if needs_confirm:
                prompt = self._format_confirmation_prompt(spec, validated_args)
                remaining = [tc for (_s, _a, tc) in list(queue)[1:]]
                pending_actions_log = [
                    *records,
                    {"name": spec.name, "arguments": tool_call.arguments, "pending": True},
                ]

                if history_id is None:
                    history_id = self._record(
                        CommandHistoryEntry(
                            source=source,
                            raw_input=raw_input,
                            transcript=transcript,
                            actions=pending_actions_log,
                            status="awaiting_confirmation",
                            confirmation_state="pending",
                            assistant_response=prompt,
                            duration_ms=int((time.monotonic() - started_at) * 1000),
                        )
                    )
                else:
                    self.history_repo.update_status(
                        history_id,
                        status="awaiting_confirmation",
                        confirmation_state="pending",
                        assistant_response=prompt,
                        actions=pending_actions_log,
                    )

                pending: PendingConfirmation = self.confirmation_gate.create(
                    action_name=spec.name,
                    arguments=tool_call.arguments,
                    prompt=prompt,
                    safety_level=spec.safety_level,
                    remaining_calls=remaining,
                    source=source,
                    raw_input=raw_input,
                    history_id=history_id,
                )
                self._pending_exec_meta[pending.token] = (
                    exec_actions,
                    collected_msgs,
                    records,
                    started_at,
                    transcript,
                    errors,
                    step_count,
                    accumulated_entities,
                )
                self._set_state(AssistantState.AWAITING_CONFIRMATION)
                self._speak_safely(prompt, speak=speak)
                return PipelineResult(
                    state=AssistantState.AWAITING_CONFIRMATION,
                    status="awaiting_confirmation",
                    transcript=transcript,
                    message=prompt,
                    confirmation_token=pending.token,
                    confirmation_prompt=prompt,
                    history_id=history_id,
                    actions_executed=exec_actions,
                )

            if step_count >= self.MAX_EXECUTION_STEPS:
                err_msg = (
                    f"Limite máximo de {self.MAX_EXECUTION_STEPS} passos de execução atingido; "
                    "execução interrompida para evitar ciclo infinito."
                )
                records.append(
                    {
                        "name": spec.name,
                        "arguments": tool_call.arguments,
                        "success": False,
                        "error_code": "max_steps_exceeded",
                        "message": err_msg,
                    }
                )
                history_id = self._save_terminal_history(
                    history_id=history_id,
                    source=source,
                    raw_input=raw_input,
                    transcript=transcript,
                    actions=records,
                    status="execution_error",
                    confirmation_state=confirmation_state,
                    assistant_response=err_msg,
                    error_message=err_msg,
                    started_at=started_at,
                )
                self._set_state(AssistantState.RESPONDING)
                self._speak_safely(err_msg, speak=speak)
                self._set_state(AssistantState.IDLE)
                return PipelineResult(
                    state=AssistantState.IDLE,
                    status="execution_error",
                    transcript=transcript,
                    message=err_msg,
                    error_message=err_msg,
                    history_id=history_id,
                    actions_executed=exec_actions,
                )

            skip_first_confirmation = False
            spec, validated_args, tool_call = queue.popleft()
            step_count += 1
            self._set_state(AssistantState.EXECUTING)

            try:
                action_result = spec.handler(validated_args)
            except Exception as exc:
                err_msg = f"Erro ao executar '{spec.name}': {exc}"
                records.append(
                    {
                        "name": spec.name,
                        "arguments": tool_call.arguments,
                        "success": False,
                        "error": str(exc),
                    }
                )
                if tool_call.continue_on_error:
                    errors.append(err_msg)
                    collected_msgs.append(err_msg)
                    continue

                history_id = self._save_terminal_history(
                    history_id=history_id,
                    source=source,
                    raw_input=raw_input,
                    transcript=transcript,
                    actions=records,
                    status="execution_error",
                    confirmation_state=confirmation_state,
                    assistant_response=err_msg,
                    error_message=str(exc),
                    started_at=started_at,
                )
                self._set_state(AssistantState.RESPONDING)
                self._speak_safely(err_msg, speak=speak)
                self._set_state(AssistantState.IDLE)
                return PipelineResult(
                    state=AssistantState.IDLE,
                    status="execution_error",
                    transcript=transcript,
                    message=err_msg,
                    error_message=str(exc),
                    history_id=history_id,
                    actions_executed=exec_actions,
                )

            if not action_result.success:
                err_detail = (
                    action_result.message
                    or action_result.error_code
                    or f"Falha ao executar '{spec.name}'."
                )
                records.append(
                    {
                        "name": spec.name,
                        "arguments": tool_call.arguments,
                        "success": False,
                        "error_code": action_result.error_code,
                        "message": action_result.message,
                    }
                )
                if tool_call.continue_on_error:
                    errors.append(err_detail)
                    if action_result.message:
                        collected_msgs.append(action_result.message)
                    continue

                history_id = self._save_terminal_history(
                    history_id=history_id,
                    source=source,
                    raw_input=raw_input,
                    transcript=transcript,
                    actions=records,
                    status="execution_error",
                    confirmation_state=confirmation_state,
                    assistant_response=action_result.message,
                    error_message=action_result.error_code or action_result.message,
                    started_at=started_at,
                )
                self._set_state(AssistantState.RESPONDING)
                self._speak_safely(action_result.message, speak=speak)
                self._set_state(AssistantState.IDLE)
                return PipelineResult(
                    state=AssistantState.IDLE,
                    status="execution_error",
                    transcript=transcript,
                    message=action_result.message,
                    error_message=action_result.error_code or action_result.message,
                    history_id=history_id,
                    actions_executed=exec_actions,
                )

            if self._cancelled():
                return self._stopped()
            if spec.category == "inspection":
                inspections.append({"name": spec.name, "data": action_result.data, "message": action_result.message})
            # Action succeeded
            exec_actions.append(spec.name)
            records.append(
                {
                    "name": spec.name,
                    "arguments": tool_call.arguments,
                    "success": True,
                    "data": action_result.data,
                }
            )
            if action_result.message:
                collected_msgs.append(action_result.message)

            if action_result.context_updates:
                self.context_window.update_entities(action_result.context_updates)
                accumulated_entities.update(action_result.context_updates)

            if action_result.follow_up_calls:
                try:
                    follow_ups = self._validate_calls(action_result.follow_up_calls)
                except (ActionNotFoundError, ActionValidationError) as exc:
                    err_msg = f"Erro ao validar passos seguintes de '{spec.name}': {exc}"
                    history_id = self._save_terminal_history(
                        history_id=history_id,
                        source=source,
                        raw_input=raw_input,
                        transcript=transcript,
                        actions=records,
                        status="validation_error",
                        confirmation_state=confirmation_state,
                        assistant_response=err_msg,
                        error_message=str(exc),
                        started_at=started_at,
                    )
                    self._set_state(AssistantState.RESPONDING)
                    self._speak_safely(err_msg, speak=speak)
                    self._set_state(AssistantState.IDLE)
                    return PipelineResult(
                        state=AssistantState.IDLE,
                        status="validation_error",
                        transcript=transcript,
                        message=err_msg,
                        error_message=str(exc),
                        history_id=history_id,
                        actions_executed=exec_actions,
                    )
                queue.extendleft(reversed(follow_ups))

        final_message = " ".join(m for m in collected_msgs if m).strip()

        if errors:
            combined_error = "; ".join(errors)
            if not final_message:
                final_message = f"Execução concluída com falhas parciais: {combined_error}"
            if exec_actions or accumulated_entities:
                self.context_window.add_turn(
                    user_text=raw_input,
                    assistant_message=final_message,
                    actions_executed=exec_actions,
                    entities=accumulated_entities,
                )
            history_id = self._save_terminal_history(
                history_id=history_id,
                source=source,
                raw_input=raw_input,
                transcript=transcript,
                actions=records,
                status="execution_error",
                confirmation_state=confirmation_state,
                assistant_response=final_message,
                error_message=combined_error,
                started_at=started_at,
            )
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(final_message, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="execution_error",
                transcript=transcript,
                message=final_message,
                error_message=combined_error,
                history_id=history_id,
                actions_executed=exec_actions,
            )

        if self.conversation_active and inspections and len(inspections) == len(exec_actions):
            summarize = getattr(self.interpreter, "summarize_inspection", None)
            if summarize:
                try:
                    ctx = self._build_interpretation_context(raw_input)
                    final_message = summarize(ctx, inspections) or final_message
                except Exception:
                    logger.warning("Resumo indisponível. Usando a resposta da consulta.")
                if self._cancelled():
                    return self._stopped()
        if not final_message:
            final_message = "Comando executado com sucesso."

        self.context_window.add_turn(
            user_text=raw_input,
            assistant_message=final_message,
            actions_executed=exec_actions,
            entities=accumulated_entities,
        )
        history_id = self._save_terminal_history(
            history_id=history_id,
            source=source,
            raw_input=raw_input,
            transcript=transcript,
            actions=records,
            status="success",
            confirmation_state=confirmation_state,
            assistant_response=final_message,
            error_message=None,
            started_at=started_at,
        )

        self._set_state(AssistantState.RESPONDING)
        self._speak_safely(final_message, speak=speak)
        self._set_state(AssistantState.IDLE)

        return PipelineResult(
            state=AssistantState.IDLE,
            status="success",
            transcript=transcript,
            message=final_message,
            history_id=history_id,
            actions_executed=exec_actions,
        )

    def _save_terminal_history(
        self,
        *,
        history_id: int | None,
        source: str,
        raw_input: str,
        transcript: str | None,
        actions: list[dict[str, Any]],
        status: str,
        confirmation_state: str,
        assistant_response: str,
        error_message: str | None,
        started_at: float,
    ) -> int | None:
        duration_ms = int((time.monotonic() - started_at) * 1000)
        if history_id is not None:
            self.history_repo.update_status(
                history_id,
                status=status,
                confirmation_state=confirmation_state,
                assistant_response=assistant_response,
                error_message=error_message,
                actions=actions,
                duration_ms=duration_ms,
            )
            return history_id

        return self._record(
            CommandHistoryEntry(
                source=source,
                raw_input=raw_input,
                transcript=transcript,
                actions=actions,
                status=status,
                confirmation_state=confirmation_state,
                assistant_response=assistant_response,
                error_message=error_message,
                duration_ms=duration_ms,
            )
        )
