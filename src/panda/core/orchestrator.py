"""End-to-end orchestrator state machine for Panda."""

from __future__ import annotations

import logging
import re
import webbrowser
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
from panda.vision import (
    VisionSession,
    extract_screen_query,
    parse_vision_research_request,
)
from panda.vision import Request as VisionRequest
from panda import desktop_input, research
from panda.documents import Draft, save_document
from panda.memory_commands import parse_memory_command
from panda.research_memory import ResearchMemory
from panda.research_references import resolve as resolve_research
from panda.research_retrieval import is_freshness_request, select_relevant
from panda.semantic_resolver import needs_semantic_resolution, resolve_semantic
from panda.working_memory import WorkingMemory, extract_query_metadata
from panda.audio.base import AudioCaptureBackend, AudioCaptureError
from panda.audio.capture import QtAudioCapture, SoundDeviceCapture, create_audio_capture
from panda.audio.chime import play_listen_chime
from panda.ai.personality import load_personality
from panda.ai.conversation import smart_dictation, spoken, voice_request
from panda import writing, writing_input, verification
from panda.audio.wake_word import normalize_phrase
from panda.config import PandaConfig, load_effective_config
from panda.core.context import ContextWindow
from panda.ai.reasoning import strip_override
from panda.ai.reasoning_metrics import get_metrics, reset_metrics
from panda.ai.reasoning_runtime import Turn, current_turn
from panda.core.multi_step import run_multi_step_interpretation
from panda.core.task_runner import (
    StepResult,
    TaskPlan,
    TaskRunner,
    TaskRunResult,
    TaskStatus,
    TaskStep,
    build_open_and_write_plan,
    build_research_write_plan,
    parse_composite_task,
    parse_open_and_write_task,
)
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import (
    ActionDependencies,
    ActionNotFoundError,
    ActionSpec,
    SafetyLevel,
    ActionValidationError,
    ToolCall,
)
from panda.registry.security import ConfirmationGate, PendingConfirmation
from panda.storage.database import DatabaseManager
from panda.storage.models import CommandHistoryEntry
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    MemoriesRepo,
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
    RESEARCH = "research"
    AWAITING_FOLLOWUP = "awaiting_followup"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    AWAITING_CLARIFICATION = "awaiting_clarification"
    EXECUTING = "executing"
    RESPONDING = "responding"


class FollowupCapture(threading.Event):
    """Cancellable short follow-up capture window after a normal assistant reply."""


class PromptFollowupCapture(FollowupCapture):
    """Cancellable follow-up window for confirmation/clarification prompts (question timeout)."""


class QuestionCapture(FollowupCapture):
    """Cancellable voice turn following a conversational question."""


EXACT_FAREWELL_PHRASES: frozenset[str] = frozenset({
    "e isso",
    "era so isso",
    "era isso",
    "so isso",
    "pode descansar",
    "obrigado panda",
    "obrigada panda",
    "obrigado",
    "obrigada",
    "valeu",
    "valeu panda",
    "pode encerrar",
    "ate mais",
    "nao preciso de mais nada",
    "encerrar chamado",
    "tchau",
    "tchau panda",
    "flw",
    "falou",
})


def is_exact_farewell(text: str) -> bool:
    """Detect short farewells strictly by exact normalized phrase match (never substring)."""
    norm = normalize_phrase(text)
    if not norm:
        return False
    for prefix in ("ei panda ", "ok panda ", "panda "):
        if norm.startswith(prefix):
            norm = norm.removeprefix(prefix).strip()
            break
    return norm in EXACT_FAREWELL_PHRASES


_NOISE_ONLY_PHRASES: frozenset[str] = frozenset({
    "hum", "humm", "hmmm", "hm", "hmm", "ahn", "ahnn", "ah", "eh",
    "uh", "uhm", "mm", "mmm", "ha", "haa",
})


def is_noise_only(text: str) -> bool:
    """Return True for empty, punctuation-only, sub-2-alnum, or pure hesitation utterances."""
    norm = normalize_phrase(text)
    if not norm:
        return True
    alnum_count = sum(1 for ch in norm if ch.isalnum())
    if alnum_count < 2:
        return True
    return norm in _NOISE_ONLY_PHRASES


def expects_answer(reply: DirectReply) -> bool:
    text = reply.message.rstrip().rstrip("*_").rstrip()
    if reply.expects_reply is False or not text.endswith("?"):
        return False
    last = re.split(r"[.!?\n]", text[:-1])[-1].strip()
    if last.startswith((">", '"', "“", "'", "«", "\x60")):
        return False
    phrase = normalize_phrase(last)
    if not phrase or re.search(r"\b(ne|nao e mesmo|nao acha|quem diria|nao e)$", phrase):
        return False
    return reply.expects_reply is True or bool(re.match(
        r"^(?:e |entao |agora )?(?:voce|quer|deseja|prefere|gostaria|posso|devo|"
        r"precisa|tem|qual|quais|quanto|quantos|quantas|quando|onde|como|"
        r"o que|pode|poderia|me diga|vamos|mais alguma coisa)\b", phrase))


class PipelineResult(BaseModel):
    """Structured result returned by PandaOrchestrator to CLI and GUI callers."""

    state: AssistantState
    status: str
    transcript: str | None = None
    message: str
    confirmation_token: str | None = None
    confirmation_prompt: str | None = None
    confirmation_label: str = "Confirmar"
    clarification_question: str | None = None
    clarification_options: list[str] = Field(default_factory=list)
    verification: str = ""

    @property
    def outcome(self) -> str:
        if self.status in {"execution_error", "validation_error", "ai_error"}:
            return "failed"
        if self.status in {"awaiting_confirmation", "awaiting_clarification"}:
            return "waiting"
        return self.verification

    retry_listening: bool = False
    expects_reply: bool = False
    end_session: bool = False
    emotion: str = "neutral"
    sources: list[tuple[str, str]] = Field(default_factory=list)
    error_message: str | None = None
    history_id: int | None = None
    actions_executed: list[str] = Field(default_factory=list)


class PendingClarification(BaseModel):
    """Tracks an unanswered clarification request waiting for the user's reply."""

    original_text: str
    search_browser: bool | None = None
    search_deep: bool = False
    search_document: str = ""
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
        reset_metrics()
        token = current_turn.set(Turn(self._cancelled, self.registry.validate_call))
        self._turn.inside = True
        if (not self.conversation_active and self._research_expires
                and time.monotonic() >= self._research_expires):
            self.clear_research()
        self._turn.generation = self._generation
        self._turn.session = self._session
        self._turn.private = self._session is not None and self._private_session
        try:
            self._turn.visual = False
            result = method(self, *args, **kwargs)
            if self._turn.generation != self._generation:
                self.task_runner.cancel()
                self.cancel_pending()
                return self._stopped()
            if result.status != "silence":
                if not self._turn.visual:
                    self._vision.clear()
                self._recent_reply = None
                if (result.status in {"reply", "success"} and result.message and not self.dictating
                        and not self._cancelled() and (result.sources or result.history_id or result.actions_executed)):
                    self._recent_reply = (time.monotonic() + 90, result.message[:18000], result.sources)
            if result.end_session:
                self.clear_research()
            elif result.status != "silence" and self.research_memory.items:
                self._research_expires = time.monotonic() + 90
            if self.conversation_active and result.status != "silence":
                self._last_activity = time.monotonic()
            return result
        finally:
            current_turn.reset(token)
            reset_metrics()
            self._turn.question = False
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
            num_ctx=getattr(self.config, "ollama_num_ctx", 16384),
            keep_alive=getattr(self.config, "ollama_keep_alive", "30s"),
            num_gpu=getattr(self.config, "ollama_num_gpu", -1),
        )
        if isinstance(self.interpreter, OllamaInterpreter):
            self.interpreter.configure_tasks(self.config)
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
        self._dictation_target = None
        self._dictation_started = False
        self.smart_dictating = False
        self._capture_cancel = threading.Event()
        self._writing_cancel = threading.Event()
        self._last_insertion = None
        self.on_writing_preview: Callable[[str], None] | None = None
        self.on_show_text_window: Callable[[str, str], None] | None = None
        self.on_move_avatar: Callable[[str], None] | None = None
        self.on_pause_avatar_motion: Callable[[int], None] | None = None
        self.on_resume_avatar_motion: Callable[[], None] | None = None
        self.on_request_user_input: Callable[[str, str], str | None] | None = None
        self.uia_observer: Callable[[], Any] | None = None
        from panda.core.ui_workflow import UIWorkflow
        self.task_runner = TaskRunner()
        self._generation = 0
        self.ui_workflow = UIWorkflow(self)
        self.vision_capture: Callable | None = None
        self._vision = VisionSession()
        self._recent_reply = None
        self._turn = threading.local()
        self.research_memory = ResearchMemory()
        self.working_memory = WorkingMemory()
        self._research_epoch = 0
        self._research_expires = 0.0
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

    @property
    def dictating(self) -> bool:
        return self._dictation_target is not None

    def clear_research(self) -> None:
        self._research_epoch += 1
        self.research_memory.clear()
        self.working_memory.clear()
        self._research_expires = 0.0
        if self._recent_reply and self._recent_reply[2]:
            self._recent_reply = None

    def start_conversation(self) -> None:
        if self.conversation_active:
            return
        self.cancel_pending()
        self.clear_research()
        self.context_window.clear()
        self._private_session = self.config.conversation_temporary
        self._last_activity = time.monotonic()
        self._session = threading.Event()

    def emergency_stop(self) -> None:
        self._generation += 1
        self.task_runner.emergency_stop()
        self._capture_cancel.set()
        self.interrupt_speech()
        self.stop_conversation()
        self.cancel_pending()
        self._set_state(AssistantState.IDLE)

    def stop_conversation(self) -> None:
        self.clear_research()
        self.task_runner.cancel()
        self.ui_workflow.stop()
        self.cancel_writing()
        self.cancel_vision()
        self._dictation_target = None
        self._dictation_started = False
        self.smart_dictating = False
        if self._session is None:
            return
        self._session.set()
        self._capture_cancel.set()
        self._session = None
        self.interrupt_speech()
        self.cancel_pending()
        self.context_window.clear()

    def cancel_vision(self) -> None:
        self._last_insertion = None
        self._vision.clear()
        self._recent_reply = None

    def _finish_dictation(self, message: str, speak: bool) -> PipelineResult:
        if self._cancelled():
            return self._stopped()
        self.stop_conversation()
        # The final notice belongs to the UI after the private session ends.
        self._turn.session = None
        return self._research_reply(message, speak)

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
        return ((session is not None and session.is_set()) or
                (getattr(self._turn, "inside", False) and self._turn.generation != self._generation))

    def _stopped(self) -> PipelineResult:
        self._set_state(AssistantState.IDLE)
        return PipelineResult(state=self.state, status="cancelled", message="Conversa encerrada.")

    def _record(self, entry: CommandHistoryEntry) -> int | None:
        if getattr(self._turn, "private", False) or self._cancelled():
            return None
        entry.reasoning_metrics = get_metrics()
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

    def notify_listening(self) -> None:
        play_listen_chime(enabled=self.config.listen_chime_enabled, silent_mode=self.silent_mode)

    def set_silent_mode(self, enabled: bool) -> bool:
        self.silent_mode = bool(enabled)
        return self.silent_mode

    def free_vram(self) -> str:
        """Descarrega imediatamente Ollama, Qwen3-TTS e Whisper principal da GPU."""
        freed: list[str] = []
        unload_ollama = getattr(self.interpreter, "unload_model", None)
        if callable(unload_ollama):
            try:
                if unload_ollama():
                    freed.append("Ollama")
            except Exception:
                pass
        unload_tts = getattr(self.tts_engine, "unload_model", None)
        if callable(unload_tts):
            try:
                if unload_tts():
                    freed.append("Qwen3-TTS")
            except Exception:
                pass
        unload_stt = getattr(self.stt_engine, "unload", None)
        if callable(unload_stt):
            try:
                unload_stt()
                freed.append("Whisper")
            except Exception:
                pass
        if not freed:
            return "Nenhum modelo estava carregado na VRAM no momento."
        return f"VRAM liberada! Descarreguei: {', '.join(freed)}."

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
        if (not new_config.followup_context or old_config.ollama_model != new_config.ollama_model
                or old_config.ollama_base_url != new_config.ollama_base_url
                or old_config.ollama_task_models != new_config.ollama_task_models):
            self.clear_research()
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
            self.interpreter.configure_tasks(new_config)
            self.interpreter.timeout_s = new_config.ollama_timeout_s
            self.interpreter.num_ctx = int(getattr(new_config, "ollama_num_ctx", 16384))
            self.interpreter.keep_alive = str(getattr(new_config, "ollama_keep_alive", "30s"))
            self.interpreter.num_gpu = int(getattr(new_config, "ollama_num_gpu", -1))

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

        memories_summary: list[str] = []
        try:
            mem_repo = MemoriesRepo(self.db)
            for m in mem_repo.list_all(limit=12):
                prefix = f"[{m.category}] " + (f"{m.title}: " if m.title else "")
                memories_summary.append(prefix + m.content[:140])
        except Exception:
            memories_summary = []

        runtime_parts: list[str] = []
        deps = getattr(self, "action_deps", None)
        focus_svc = getattr(deps, "focus_service", None) if deps is not None else None
        if focus_svc is not None and focus_svc.is_active and focus_svc.active_session is not None:
            runtime_parts.append(
                f"- Modo Foco: ATIVO (faltam {focus_svc.remaining_minutes()} min, "
                f"objetivo: '{focus_svc.active_session.goal}')."
            )
        else:
            runtime_parts.append("- Modo Foco: INATIVO.")
        rem_svc = getattr(deps, "reminders_service", None) if deps is not None else None
        if rem_svc is not None and hasattr(rem_svc, "next_timer_remaining"):
            try:
                nxt = rem_svc.next_timer_remaining()
                if nxt is not None:
                    runtime_parts.append(f"- Timer ativo: '{nxt[0]}' ({nxt[1]} s restantes).")
                else:
                    runtime_parts.append("- Timers ativos: nenhum.")
            except Exception:
                pass

        use_context = not getattr(self._turn, "question", False) or self.config.followup_context
        local = isinstance(self.interpreter, OllamaInterpreter) and self.interpreter.is_local()
        return InterpretationContext(
            personality=load_personality(self.config.data_dir) if local else "",
            conversation_active=self.conversation_active,
            proactivity_level=self.config.proactivity_level,
            user_text=user_text,
            recent_turns=self.context_window.get_recent_turns() if use_context else [],
            preferences=preferences,
            available_apps=available_apps,
            available_sites=available_sites,
            available_routines=available_routines,
            memories=memories_summary if local and not getattr(self._turn, "private", False) else [],
            recent_entities=self.context_window.get_entities() if use_context else {},
            clarification_history=list(clarification_history or []),
            runtime_status="\n".join(runtime_parts),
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
        is_question = isinstance(followup, QuestionCapture)
        is_followup_window = isinstance(followup, FollowupCapture)
        if is_followup_window:
            self._set_state(AssistantState.AWAITING_FOLLOWUP)
        else:
            self._set_state(AssistantState.LISTENING)
        if not self._custom_stt and isinstance(self.stt_engine, FasterWhisperSTT):
            self.stt_engine.warm_up_local()
        try:
            limit = self.config.audio_max_seconds
            self._turn.question = is_question
            if followup is not None and not self._turn.question:
                limit = min(limit, 8.0)
            if self.conversation_active:
                left = self.config.conversation_timeout_s - (time.monotonic() - self._last_activity)
                limit = max(0.1, min(limit, left))
            if self._cancelled():
                return self._stopped()
            if hasattr(self.audio_capture, "cancel_event"):
                self.audio_capture.cancel_event = followup if followup is not None else (
                    self._capture_cancel
                )
            if hasattr(self.audio_capture, "on_speech_start"):
                if is_followup_window:
                    def _on_speech_start() -> None:
                        if self.state == AssistantState.AWAITING_FOLLOWUP:
                            self._set_state(AssistantState.LISTENING)
                    self.audio_capture.on_speech_start = _on_speech_start
                else:
                    self.audio_capture.on_speech_start = None
            start_timeout: float | None = None
            if is_question or isinstance(followup, PromptFollowupCapture):
                start_timeout = float(self.config.followup_question_timeout_s)
            elif is_followup_window:
                start_timeout = float(self.config.followup_timeout_s)
            if hasattr(self.audio_capture, "on_capture_ready"):
                self.audio_capture.on_capture_ready = self.notify_listening
            else:
                self.notify_listening()
            try:
                audio = self.audio_capture.capture_utterance(
                    max_seconds=limit,
                    **({"start_timeout_s": start_timeout} if start_timeout is not None else {}),
                    silence_timeout_s=self.config.audio_silence_timeout_s,
                )
            finally:
                if hasattr(self.audio_capture, "on_capture_ready"):
                    self.audio_capture.on_capture_ready = None
                if hasattr(self.audio_capture, "on_speech_start"):
                    self.audio_capture.on_speech_start = None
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
        if (
            is_followup_window
            and (
                isinstance(self.audio_capture, (SoundDeviceCapture, QtAudioCapture))
                or getattr(self.audio_capture, "supports_silence_timeout", False) is True
            )
            and not audio.to_pcm_bytes()
        ):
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

        if self._turn.question and normalize_phrase(transcript) in {
            "nao", "nao obrigado", "nao obrigada", "nao valeu", "valeu", "obrigado",
            "obrigada", "deixa pra la", "cancelar", "so isso", "era so isso", "pode encerrar",
        }:
            return self._research_reply("Tudo bem.", speak, transcript=transcript)
        if not self.dictating and is_noise_only(transcript):
            self._set_state(AssistantState.IDLE)
            return PipelineResult(state=AssistantState.IDLE, status="silence", message="")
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
        turn = current_turn.get()
        if turn and not self.dictating:
            turn.request = cleaned
            cleaned = strip_override(cleaned) or cleaned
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
        if self.dictating:
            if mode in {"parar ditado", "parar o ditado", "encerrar ditado", "encerrar o ditado",
                        "fim do ditado", "sair do modo ditado", "encerrar conversa", "pare o ditado",
                        "pare de ditar", "parar de ditar", "desativar modo ditado"}:
                return self._finish_dictation("Ditado encerrado.", speak)
            target = self._dictation_target
            if self._cancelled():
                return self._stopped()
            try:
                if self.smart_dictating:
                    self._set_state(AssistantState.INTERPRETING)
                    cleaned = smart_dictation(self.interpreter, cleaned)
                    if self._cancelled() or not self.dictating:
                        return self._stopped()
                    if not cleaned:
                        self._set_state(AssistantState.IDLE)
                        return PipelineResult(state=self.state, status="silence", message="")
                value = (" " if self._dictation_started else "") + cleaned
                desktop_input.send_input(desktop_input.InputRequest("type", value), target)
                self._dictation_started = True
            except RuntimeError as exc:
                return self._finish_dictation(f"Ditado interrompido. {exc}", speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(state=self.state, status="reply", message="Ditado ativo.")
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

        # Camada 1 — Despedida instantânea (0 ms, correspondência exata, sem chamar Ollama)
        if (
            self.config.farewell_ends_session
            and is_exact_farewell(cleaned)
        ):
            if self.conversation_active:
                self.stop_conversation()
                return self._stopped()
            self.task_runner.cancel()
            self.ui_workflow.stop()
            self.cancel_pending()
            msg = "Tá bom, qualquer coisa me chama!"
            self._set_state(AssistantState.RESPONDING)
            self._speak_safely(msg, speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="reply",
                transcript=transcript,
                message=msg,
                expects_reply=False,
                end_session=True,
            )

        if not self.dictating and source == "voice" and is_noise_only(cleaned):
            self._set_state(AssistantState.IDLE)
            return PipelineResult(state=AssistantState.IDLE, status="silence", message="")

        # Fase 2.3 — Controles de tarefa multi-etapas pausada/ativa
        if self.task_runner.active_task is not None and not self.dictating:
            if mode in {"cancelar tarefa", "cancela a tarefa", "cancelar a tarefa", "cancela tarefa"}:
                task_res = self.task_runner.cancel()
                return self._research_reply(task_res.message, speak, transcript=transcript, status="cancelled")
            if self.task_runner.active_task.status == TaskStatus.PAUSED:
                swap = re.fullmatch(
                    r"(?:trocar destino para|troca(?:r)? o destino para|muda(?:r)?(?: o)? destino para|"
                    r"escrev[ae] no|escrev[ae] na)\s+(.+?)[.!?]*",
                    cleaned,
                    re.IGNORECASE,
                )
                if swap and not self.task_runner.active_task.shared_data.get("ui_workflow"):
                    new_app = swap.group(1).strip()
                    self.task_runner.update_target(new_app)
                    self.task_runner.uia_observer = self.uia_observer
                    task_res = self.task_runner.resume()
                    return self._task_run_to_result(task_res, transcript, speak)
                if self.confirmation_gate.is_negative_ptbr(cleaned) or mode in {
                    "nao", "nao obrigado", "nao obrigada", "descartar", "cancelar",
                }:
                    task_res = self.task_runner.resume(approved=False)
                    return self._task_run_to_result(task_res, transcript, speak)
                if self.confirmation_gate.is_affirmative_ptbr(cleaned) or mode in {
                    "continuar", "pode continuar", "ja foquei", "sim", "pode inserir",
                    "sim pode inserir", "confirmar", "pode escrever", "pode colocar",
                    "claro", "pode",
                }:
                    self.task_runner.uia_observer = self.uia_observer
                    task_res = self.task_runner.resume(approved=True)
                    return self._task_run_to_result(task_res, transcript, speak)
                # Nunca vazar para o Ollama enquanto a tarefa estiver pausada aguardando confirmação.
                active_plan = self.task_runner.active_task
                reminder = "Ainda estou aguardando sua confirmação para inserir. Diga 'sim' para inserir ou 'cancelar'."
                if active_plan.shared_data.get("ui_workflow"):
                    reminder = active_plan.pause_reason or "Continuar a tarefa?"
                self._set_state(AssistantState.AWAITING_CONFIRMATION)
                self._speak_safely(reminder, speak=speak)
                return PipelineResult(
                    state=AssistantState.AWAITING_CONFIRMATION,
                    status="awaiting_confirmation",
                    transcript=transcript,
                    message=reminder,
                    confirmation_token=f"task:{active_plan.confirmation_id}",
                    confirmation_prompt=active_plan.pause_reason or reminder,
                    confirmation_label="Confirmar" if active_plan and active_plan.shared_data.get("ui_workflow") else "Inserir",
                    verification=verification.VerificationStatus.WAITING.value,
                )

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
            if active_pending.action_name == "inserir_rascunho":
                if mode in {"pode inserir", "pode escrever", "pode colocar", "pode colar",
                            "pode digitar", "insira", "sim pode inserir", "sim pode escrever"}:
                    return self.confirm_pending(active_pending.token, approved=True, speak=speak)
                if mode in {"descartar", "descartar texto", "nao obrigado", "parar escrita", "cancela",
                            "deixe pra la", "deixa pra la", "deixa para la", "deixe para la"}:
                    return self.confirm_pending(active_pending.token, approved=False, speak=speak)
                if writing.is_revision(cleaned):
                    previous = self.confirmation_gate.resolve(active_pending.token, False)
                    if previous:
                        return self._write(previous.arguments["request"], source, transcript, speak,
                                           previous=previous.arguments, revision=cleaned)
            if ((active_pending.action_name == research.BROWSER_ACTION and mode in {
                "pode abrir", "abra no navegador", "sim pode abrir"
            }) or (active_pending.action_name == research.READ_ACTION and mode in {
                "pronto", "ja desbloqueei", "desbloqueei", "pode ler", "ler resultados",
                "leia os resultados", "ja desbloqueei pode ler"
            })):
                return self.confirm_pending(active_pending.token, approved=True, speak=speak)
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

        command = re.sub(r"^(?:(?:ei|ok)\s+)?panda[,\s]+", "", cleaned, flags=re.I)
        if self._cancelled():
            return self._stopped()
        if self._pending_clarification is None:
            try:
                outcome = self.ui_workflow.route(command)
            except ValueError as exc:
                outcome = str(exc) if type(exc) is ValueError else "Parâmetros inválidos. Reformule o pedido."
            except Exception:
                outcome = "Não consegui preparar a automação. Confira a janela e o modelo local."
            if self._cancelled():
                return self._stopped()
            if isinstance(outcome, TaskRunResult):
                return self._task_run_to_result(outcome, transcript, speak)
            if isinstance(outcome, str):
                return self._research_reply(outcome, speak, transcript=transcript)
            if (self.config.followup_context and mode in {"leia tudo", "le tudo", "leia a resposta toda", "leia a resposta completa"}
                    and self._recent_reply and self._recent_reply[0] > time.monotonic()):
                _, message, links = self._recent_reply
                self._set_state(AssistantState.RESPONDING)
                self._speak_safely(spoken(message, full=True), speak=speak)
                self._set_state(AssistantState.IDLE)
                return PipelineResult(state=self.state, status="reply", transcript=transcript,
                                      message=message, sources=links)
            if (self.config.followup_context and mode in {"resume isso", "resuma isso", "so me fala os nomes", "so os nomes",
                         "me explica de um jeito mais simples", "me da mais detalhes"}
                    and self._recent_reply and self._recent_reply[0] > time.monotonic()
                    and isinstance(self.interpreter, OllamaInterpreter) and self.interpreter.is_local()):
                from panda.vision_model import analyze
                _, evidence, links = self._recent_reply
                self._set_state(AssistantState.INTERPRETING)
                try:
                    text = analyze(self.interpreter, cleaned, [], evidence, research=True,
                                   profile=load_personality(self.config.data_dir))
                except RuntimeError as exc:
                    return self._research_reply(str(exc), speak)
                if text == "NEED_REGION":
                    text = "A resposta anterior não tem informação suficiente para isso."
                return self._research_reply(text, speak, transcript=transcript, sources=links)
            check = verification.parse(command)
            if check is not None:
                self._set_state(AssistantState.VISION)
                message, outcome = verification.check_region(
                    check, self._last_insertion, self.vision_capture, self._cancelled)
                result = self._research_reply(message, speak, transcript=transcript)
                result.verification = outcome
                return result
            # Fase 3.1 — Ponte segura Visão -> Pesquisa (erro/música/info na tela)
            vr = parse_vision_research_request(cleaned)
            if vr is not None:
                return self._run_vision_research(vr, transcript, speak)

            # Fase 2.3 — Tarefas compostas (antes de writing/desktop_input que exigem janela já focada)
            if self.task_runner.active_task is None:
                composite = parse_composite_task(cleaned)
                if composite is not None:
                    return self._run_composite_task(composite, cleaned, transcript, speak)
                open_write = parse_open_and_write_task(cleaned)
                if open_write is not None:
                    return self._run_open_and_write_task(open_write, cleaned, transcript, speak)
            composition = writing.parse_request(command)
            if composition:
                return self._write(composition, source, transcript, speak)
        request = desktop_input.parse_input(command)
        dictate = mode in {"modo ditado", "iniciar ditado", "iniciar o ditado", "ative o modo ditado",
                           "ativar modo ditado", "ativar o modo ditado", "comecar o ditado", "comecar ditado",
                           "ativa o modo ditado", "inicie o ditado", "iniciar modo ditado"}
        variant = re.fullmatch(
            r"(?:(?:inici[ae]r?|ativ[ae]r?|comecar) (?:o )?)?(?:modo )?ditado (inteligente|literal)", mode)
        smart = bool(variant and variant[1] == "inteligente")
        dictate = dictate or bool(variant)
        if (request or dictate) and self._pending_clarification is None:
            if smart and (not isinstance(self.interpreter, OllamaInterpreter) or not self.interpreter.is_local()):
                return self._research_reply("Escolha um modelo local para o ditado inteligente.", speak)
            target = desktop_input.active_target()
            if not target:
                return self._research_reply("Deixe a janela de destino em foco e faça o pedido por voz.", speak)
            kind, value = ("dictate", "") if dictate else (request.kind, request.value)
            label = {"type": f"digitar {len(value)} caracteres", "shortcut": f"pressionar {value}",
                     "dictate": "iniciar o ditado"}[kind]
            if smart:
                label = "iniciar o ditado inteligente"
            prompt = f"Posso {label} em {target[2][:90]}? Mantenha a janela em foco."
            pending = self.confirmation_gate.create(
                action_name="entrada_teclado", arguments={"kind": kind, "value": value, "target": target, "smart": smart},
                prompt=prompt, safety_level=SafetyLevel.MODERATE, source=source)
            self._set_state(AssistantState.AWAITING_CONFIRMATION)
            self._speak_safely(prompt, speak=speak)
            return PipelineResult(state=self.state, status="awaiting_confirmation", transcript=transcript,
                                  message=prompt, confirmation_prompt=prompt, confirmation_token=pending.token)
        if re.match(r"^(?:(?:pode|poderia) )?(pressione|pressiona|pressionar|aperte|aperta|apertar|tecle|use o atalho)\b", mode):
            return self._research_reply("Diga uma tecla ou uma combinação por vez, como Control mais S.", speak)
        browser_query = None
        pending_topic = self._pending_clarification
        routed = voice_request(cleaned) if source == "voice" else cleaned
        if not pending_topic:
            from panda.services.focus_mode import parse_start_focus_command, parse_stop_focus_command
            from panda.services.reminders import parse_cancel_timer_command, parse_timer_command

            if parse_cancel_timer_command(routed):
                deps = getattr(self, "action_deps", None)
                if deps is not None and deps.db is not None:
                    from panda.services.reminders import RemindersService
                    from panda.storage.repositories import RemindersRepo

                    rem_svc = getattr(deps, "reminders_service", None)
                    if rem_svc is None:
                        rem_svc = RemindersService(RemindersRepo(deps.db))
                        deps.reminders_service = rem_svc
                    count = rem_svc.cancel_pending_timers()
                    if count == 0:
                        return self._research_reply("Não há nenhum temporizador ativo no momento.", speak, transcript=transcript)
                    label = "temporizador cancelado" if count == 1 else f"{count} temporizadores cancelados"
                    return self._research_reply(f"Pronto, {label}.", speak, transcript=transcript, status="success")

            if parse_stop_focus_command(routed):
                deps = getattr(self, "action_deps", None)
                focus_svc = getattr(deps, "focus_service", None) if deps is not None else None
                if focus_svc is not None and focus_svc.is_active:
                    rec = focus_svc.stop_session(completed=False)
                    focused_min = round((rec.focused_seconds if rec else 0.0) / 60.0, 1)
                    msg = f"Modo Foco encerrado. Você ficou focado por {focused_min} minuto(s)."
                    return self._research_reply(msg, speak, transcript=transcript, status="success")
                return self._research_reply("Não há nenhuma sessão de foco ativa no momento.", speak, transcript=transcript)

            start_focus = parse_start_focus_command(routed)
            if start_focus is not None:
                goal, duration_min = start_focus
                deps = getattr(self, "action_deps", None)
                if deps is not None:
                    from panda.services.focus_mode import FocusModeService
                    from panda.storage.repositories import FocusRepo

                    focus_svc = getattr(deps, "focus_service", None)
                    if focus_svc is None:
                        repo = FocusRepo(deps.db) if deps.db is not None else None
                        focus_svc = FocusModeService(focus_repo=repo, config=deps.config)
                        deps.focus_service = focus_svc
                    session = focus_svc.start_session(goal, duration_minutes=duration_min)
                    msg = (
                        f"Modo Foco ativado para '{session.goal}' por {session.planned_minutes} minutos. "
                        "Vou te avisar se você se distrair!"
                    )
                    return self._research_reply(msg, speak, transcript=transcript, status="success")

            timer_req = parse_timer_command(routed)
            if timer_req is not None:
                duration_min, label = timer_req
                deps = getattr(self, "action_deps", None)
                if deps is not None and deps.db is not None:
                    from panda.services.reminders import RemindersService
                    from panda.storage.repositories import RemindersRepo

                    rem_svc = getattr(deps, "reminders_service", None)
                    if rem_svc is None:
                        rem_svc = RemindersService(RemindersRepo(deps.db))
                        deps.reminders_service = rem_svc
                    rem_svc.set_timer(duration_min, label=label)
                    pretty_min = (
                        f"{int(round(duration_min * 60))} segundo(s)"
                        if duration_min < 1.0
                        else f"{int(duration_min) if float(duration_min).is_integer() else round(duration_min, 1)} minuto(s)"
                    )
                    msg = f"Temporizador '{label}' marcado para daqui a {pretty_min}."
                    return self._research_reply(msg, speak, transcript=transcript, status="success")
        search = research.parse_query(routed)
        if not pending_topic and self.config.followup_context and (
            self.research_memory.items
            or self.working_memory.peek_clarification() is not None
            or parse_memory_command(routed) is not None
        ):
            if not search or not (search.browser or search.links or search.document):
                contextual = self._research_followup(routed, source, transcript, speak, search)
                if contextual is not None:
                    return contextual
        if (not search and not pending_topic and getattr(self._turn, "question", False)
                and self.config.followup_context):
            turns = self.context_window.get_recent_turns()
            if turns:
                last = turns[-1]
                offer = research.accepted_recipe(normalize_phrase(last.user_text),
                                                 normalize_phrase(last.assistant_message.splitlines()[-1]), mode)
                if offer:
                    return self._research(offer, source, transcript, speak, offer_save=True)
        if pending_topic and pending_topic.search_browser is not None:
            self._pending_clarification = None
            if mode in {"cancelar", "cancela", "deixa pra la", "nao"}:
                return self._research_reply("Pesquisa cancelada.", speak, status="cancelled")
            if search is None:
                search = research.parse_query("Pesquise " + cleaned)
                if search:
                    search = research.SearchRequest(search.query, search.browser or pending_topic.search_browser,
                                                    pending_topic.search_deep or search.deep, search.links,
                                                    pending_topic.search_document or search.document)
        # Visual data never enters the tool-enabled prompt or the history database.
        if self._pending_clarification is None:
            if search is not None:
                if not search.query:
                    question = "O que você quer que eu pesquise?"
                    self._pending_clarification = PendingClarification(
                        original_text=cleaned, search_browser=search.browser, search_deep=search.deep,
                        search_document=search.document,
                        question=question, missing_slots=["research_topic"], source=source,
                    )
                    self._set_state(AssistantState.AWAITING_CLARIFICATION)
                    self._speak_safely(question, speak=speak)
                    return PipelineResult(state=self.state, status="awaiting_clarification",
                                          message=question, clarification_question=question,
                                          transcript=transcript)
                if not search.browser:
                    return self._research(search, source, transcript, speak)
                if research.sensitive(search.query) or len(search.query) > 350:
                    return self._research_reply("Use termos curtos e sem dados pessoais.", speak)
                browser_query = search.query
            request = None if browser_query else self._vision.route(mode, self.conversation_active)
            if request is not None:
                self._set_state(AssistantState.VISION)
                try:
                    self._turn.visual = True
                    answer = self._vision.run(
                        request, cleaned, self.interpreter, self.vision_capture,
                        self.conversation_active, self._cancelled,
                        profile=load_personality(self.config.data_dir) if not request.verbatim else "",
                    )
                    if self._cancelled():
                        return self._stopped()
                    if answer is None:
                        return PipelineResult(state=AssistantState.IDLE, status="cancelled",
                                              message="Análise cancelada.", transcript=transcript)
                    self._set_state(AssistantState.RESPONDING)
                    self._speak_safely(answer.speech, speak=speak)
                    # Mantém contexto visual apenas em RAM (nunca gravado no histórico SQLite).
                    self.context_window.add_turn(
                        user_text=cleaned,
                        assistant_message=answer.message,
                        actions_executed=["vision"],
                    )
                    return PipelineResult(state=AssistantState.IDLE, status="reply",
                                          message=answer.message, transcript=transcript)
                finally:
                    self._set_state(AssistantState.IDLE)

        # 3. Handle pending clarification
        clarification_notes: list[str] = []
        raw_input_for_history = cleaned
        interpret_text = routed or cleaned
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
        # Only the explicit browser route below can issue a browser search.
        tools = [t for t in self.registry.export_ollama_tools() if t["function"]["name"] != "search_web"]
        if isinstance(self.interpreter, OllamaInterpreter) and not self.interpreter.is_local():
            if self.conversation_active:
                self.stop_conversation()
                return PipelineResult(state=self.state, status="cancelled",
                                      message="Escolha um modelo local no Ollama para conversar.")
            tools = [t for t in tools if self.registry.get(t["function"]["name"]).category != "inspection"]
        if self.conversation_active:
            tools = [t for t in tools if t["function"]["name"] != "get_system_info"]

        _lookup_cache: dict[str, research.SearchResult] = {}
        try:
            if browser_query:
                interpretation = ExecuteActions(calls=[ToolCall(name="search_web", arguments={"query": browser_query})])
            else:
                def _lookup_for_chain(query: str) -> str:
                    if research.sensitive(query):
                        return "Consulta recusada: contém dados pessoais ou sensíveis."
                    endpoint = self.settings_repo.get("searxng_url", research.DEFAULT_URL)
                    res = research.search(query, endpoint, self.interpreter, self._cancelled, deep=False)
                    self._remember_research(query, res)
                    _lookup_cache[query.strip().casefold()] = res
                    if res.sources:
                        srcs = "; ".join(f"{t} ({u})" for t, u in res.sources[:3])
                        return f"{res.answer}\nFontes: {srcs}"
                    return res.answer

                interpretation = run_multi_step_interpretation(
                    lambda c, t: interpret_dynamic(self.interpreter, c, t, self._cancelled),
                    ctx,
                    tools,
                    self.registry,
                    max_steps=getattr(self.config, "max_reasoning_steps", 4),
                    cancelled=self._cancelled,
                    lookup_web_fn=_lookup_for_chain,
                )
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
            if not interpretation.message.strip() and interpretation.end_session:
                self._set_state(AssistantState.IDLE)
                return PipelineResult(
                    state=AssistantState.IDLE,
                    status="silence",
                    transcript=transcript,
                    message="",
                    expects_reply=False,
                    end_session=True,
                )
            if _lookup_cache:
                links = list(dict.fromkeys(link for item in _lookup_cache.values() for link in item.sources))
                return self._research_reply(interpretation.message, speak, transcript=transcript, sources=links)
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
            self._speak_safely(spoken(interpretation.message), speak=speak)
            self._set_state(AssistantState.IDLE)
            return PipelineResult(
                state=AssistantState.IDLE,
                status="reply",
                transcript=transcript,
                message=interpretation.message,
                expects_reply=False if interpretation.end_session else expects_answer(interpretation),
                end_session=bool(interpretation.end_session),
                emotion=interpretation.emotion,
                retry_listening=False if interpretation.end_session else normalize_phrase(interpretation.message).endswith(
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
            if interpretation.calls and interpretation.calls[0].name == "show_text_window":
                try:
                    spec_sw, validated_sw = self.registry.validate_call(
                        "show_text_window",
                        interpretation.calls[0].arguments,
                    )
                    if callable(self.on_show_text_window):
                        self.on_show_text_window(validated_sw.title, validated_sw.content)
                    res_sw = spec_sw.handler(validated_sw)
                    return self._research_reply(res_sw.message, speak, transcript=transcript, status="reply")
                except (ActionNotFoundError, ActionValidationError):
                    pass
            if interpretation.calls and interpretation.calls[0].name in {
                "move_avatar",
                "pause_avatar_motion",
                "resume_avatar_motion",
            }:
                act_name = interpretation.calls[0].name
                try:
                    spec_av, validated_av = self.registry.validate_call(
                        act_name,
                        interpretation.calls[0].arguments,
                    )
                    if act_name == "move_avatar" and callable(self.on_move_avatar):
                        self.on_move_avatar(validated_av.position)
                    elif act_name == "pause_avatar_motion" and callable(self.on_pause_avatar_motion):
                        self.on_pause_avatar_motion(validated_av.minutes)
                    elif act_name == "resume_avatar_motion" and callable(self.on_resume_avatar_motion):
                        self.on_resume_avatar_motion()
                    res_av = spec_av.handler(validated_av)
                    return self._research_reply(res_av.message, speak, transcript=transcript, status="reply")
                except (ActionNotFoundError, ActionValidationError):
                    pass
            if interpretation.calls and interpretation.calls[0].name == "lookup_web":
                try:
                    _spec, validated_lw = self.registry.validate_call(
                        "lookup_web",
                        interpretation.calls[0].arguments,
                    )
                    query = validated_lw.query.strip()
                    if research.sensitive(query):
                        return self._research_reply(
                            "Não posso pesquisar dados pessoais ou sensíveis na internet.",
                            speak,
                            transcript=transcript,
                            status="reply",
                        )
                    cached_lw = _lookup_cache.get(query.casefold())
                    if cached_lw is not None:
                        return self._research_reply(
                            cached_lw.answer,
                            speak,
                            transcript=transcript,
                            status="success",
                            sources=list(cached_lw.sources),
                        )
                    return self._execute_vision_search(query, transcript, speak)
                except (ActionNotFoundError, ActionValidationError):
                    pass
            if interpretation.calls and interpretation.calls[0].name == "research_and_write_task":
                try:
                    _spec, validated_rw = self.registry.validate_call(
                        "research_and_write_task",
                        interpretation.calls[0].arguments,
                    )
                    parsed_rw = {
                        "query": validated_rw.query,
                        "target_app": validated_rw.target_app,
                        "writing_prompt": validated_rw.writing_prompt,
                    }
                    return self._run_composite_task(parsed_rw, raw_input_for_history, transcript, speak)
                except (ActionNotFoundError, ActionValidationError):
                    pass
            if interpretation.calls and interpretation.calls[0].name == "open_and_write_task":
                try:
                    _spec, validated_ow = self.registry.validate_call(
                        "open_and_write_task",
                        interpretation.calls[0].arguments,
                    )
                    parsed_ow = {
                        "target_app": validated_ow.target_app,
                        "text": validated_ow.text,
                    }
                    return self._run_open_and_write_task(parsed_ow, raw_input_for_history, transcript, speak)
                except (ActionNotFoundError, ActionValidationError):
                    pass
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

    def cancel_writing(self) -> None:
        self._writing_cancel.set()

    def _write(self, request, source, transcript, speak, *, previous=None, revision=""):
        # Drafts and selections stay out of tool-enabled prompts, history and TTS.
        self._writing_cancel.clear()

        def cancelled():
            return self._writing_cancel.is_set() or self._cancelled()

        last_preview = 0.0

        def preview(text):
            nonlocal last_preview
            now = time.monotonic()
            if text and now - last_preview < 0.06:
                return
            if text:
                last_preview = now
            if self.on_writing_preview and not cancelled():
                self.on_writing_preview(text)

        if not isinstance(self.interpreter, OllamaInterpreter) or not self.interpreter.is_local():
            return self._research_reply("Escolha um modelo local do Ollama para escrever.", speak)
        self._set_state(AssistantState.INTERPRETING)
        preview("")
        try:
            target = writing_input.target()
            if previous and target != previous["target"]:
                raise RuntimeError("O destino mudou. Cancelei a revisão.")
            if previous:
                args = previous.copy()
            else:
                original = writing_input.read_selection(target) if request.selection else ""
                args = dict(target=target, original=original, request=request, evidence="", sources=[])
                if request.query:
                    if len(request.query) > 350 or research.sensitive(request.query):
                        raise RuntimeError("Reformule o tema da pesquisa sem dados pessoais.")
                    self._set_state(AssistantState.RESEARCH)
                    result = research.search(
                        request.query, self.settings_repo.get("searxng_url", research.DEFAULT_URL),
                        self.interpreter, cancelled, deep=True)
                    if not result.sources or not result.answer or result.answer.startswith("Encontrei resultados, mas"):
                        raise RuntimeError("Não consegui reunir fontes suficientes para escrever.")
                    if not cancelled():
                        self._remember_research(request.query, result)
                    args.update(evidence=result.answer, sources=result.sources)
                    self._set_state(AssistantState.INTERPRETING)
            if cancelled():
                return self._research_reply("Escrita interrompida.", False, status="cancelled")
            draft = writing.generate(
                self.interpreter, request, original=args.get("draft", args["original"]),
                evidence=args["evidence"], revision=revision, on_chunk=preview, cancelled=cancelled)
            if cancelled():
                return self._research_reply("Escrita interrompida.", False, status="cancelled")
            if not draft.strip() or len(draft) > 16000:
                raise RuntimeError("O texto ficou vazio ou muito longo. Tente um pedido mais curto.")
            if writing_input.target() != target:
                raise RuntimeError("O destino mudou. Cancelei a inserção.")
        except (RuntimeError, research.SearchFailure) as exc:
            if cancelled():
                return self._research_reply("Escrita interrompida.", False, status="cancelled")
            failure = self._research_reply(str(exc), speak, status="cancelled")
            failure.verification = "failed"
            return failure
        args["draft"] = draft
        verb = "substituir a seleção" if args["original"] else "inserir o texto"
        prompt = f"Você pode pedir ajustes. Posso {verb} em {target.title[:80]}?"
        pending = self.confirmation_gate.create(
            action_name="inserir_rascunho", source=source, arguments=args,
            prompt=prompt, safety_level=SafetyLevel.MODERATE)
        self._set_state(AssistantState.AWAITING_CONFIRMATION)
        self._speak_safely(prompt, speak=speak)
        if cancelled():
            self.confirmation_gate.resolve(pending.token, False)
            return self._research_reply("Escrita interrompida.", False, status="cancelled")
        return PipelineResult(state=self.state, status="awaiting_confirmation", transcript=transcript,
                              message=prompt + "\n\n" + draft, confirmation_prompt=prompt,
                              confirmation_token=pending.token, confirmation_label="Inserir",
                              sources=args["sources"])

    def _handle_memory_command(self, cmd, speak, transcript):
        items = self.research_memory.items
        if cmd.action == "forget_all":
            self.clear_research()
            return self._research_reply(
                "Pronto, esqueci todas as pesquisas temporárias desta sessão. Documentos salvos no cofre e memórias permanentes continuam intactos.",
                speak, transcript=transcript,
            )
        if cmd.action == "forget_last":
            removed = self.research_memory.remove_last()
            if removed is None:
                return self._research_reply("Não há pesquisas temporárias para esquecer.", speak, transcript=transcript)
            self.working_memory.forget_research_ids({removed.id})
            if self._recent_reply and self._recent_reply[2]:
                self._recent_reply = None
            return self._research_reply(
                f"Esqueci a última pesquisa: “{removed.query}”.",
                speak, transcript=transcript,
            )
        if cmd.action == "forget_ambiguous":
            return self._research_reply(
                "Qual pesquisa você quer que eu esqueça? Você pode dizer a última, todas, ou o assunto.",
                speak, transcript=transcript,
            )
        if cmd.action == "forget_topic":
            removed_list = self.research_memory.remove_matching(cmd.target)
            if not removed_list:
                return self._research_reply(
                    f"Não encontrei pesquisas temporárias sobre “{cmd.target}”.",
                    speak, transcript=transcript,
                )
            self.working_memory.forget_research_ids({it.id for it in removed_list})
            if self._recent_reply and self._recent_reply[2]:
                self._recent_reply = None
            label = "pesquisa" if len(removed_list) == 1 else "pesquisas"
            return self._research_reply(
                f"Esqueci {len(removed_list)} {label} sobre “{cmd.target}”. Documentos no cofre não foram alterados.",
                speak, transcript=transcript,
            )
        if cmd.action == "list_topics":
            stats = self.research_memory.stats()
            if stats["count"] == 0:
                return self._research_reply("Ainda não fizemos pesquisas temporárias nesta sessão.", speak, transcript=transcript)
            topics = stats["topics"]
            if topics:
                summary = ", ".join(topics[:8])
                return self._research_reply(
                    f"Nesta sessão pesquisamos {stats['count']} item(ns) sobre: {summary}.",
                    speak, transcript=transcript,
                )
            recent = "; ".join(it.query for it in items[-5:])
            return self._research_reply(
                f"Nesta sessão temos {stats['count']} pesquisa(s): {recent}.",
                speak, transcript=transcript,
            )
        if cmd.action == "list_recent":
            if not items:
                return self._research_reply("Ainda não fizemos pesquisas temporárias nesta sessão.", speak, transcript=transcript)
            lines = [f"- {it.query}" for it in items[-5:]]
            return self._research_reply(
                "Últimas pesquisas desta sessão:\n" + "\n".join(lines),
                speak, transcript=transcript,
            )
        if cmd.action == "resume_first":
            if not items:
                return self._research_reply("Não há pesquisas anteriores para retomar.", speak, transcript=transcript)
            first = items[0]
            self.research_memory.touch((first.id,))
            self.working_memory.record_turn("retoma a primeira pesquisa", intent="resume_topic", resolved_request=first.query, entities=first.entities, topic=first.topic)
            return self._research_reply(
                f"Retomando a primeira pesquisa ({first.query}):\n\n{first.answer}",
                speak, transcript=transcript, sources=first.sources,
            )
        if cmd.action == "resume_topic":
            if not items:
                return self._research_reply(
                    f"Não encontrei nenhuma pesquisa sobre “{cmd.target}” nesta sessão. Quer que eu pesquise agora?",
                    speak, transcript=transcript,
                )
            found = select_relevant(cmd.target, items, working_memory=self.working_memory, max_items=1)
            if not found:
                return self._research_reply(
                    f"Não encontrei nenhuma pesquisa sobre “{cmd.target}” nesta sessão. Quer que eu pesquise agora?",
                    speak, transcript=transcript,
                )
            chosen = found[0]
            self.research_memory.touch((chosen.id,))
            self.working_memory.record_turn(f"voltar ao assunto {cmd.target}", intent="resume_topic", resolved_request=chosen.query, entities=chosen.entities, topic=chosen.topic)
            return self._research_reply(
                f"Retomando “{chosen.query}”:\n\n{chosen.answer}",
                speak, transcript=transcript, sources=chosen.sources,
            )
        if cmd.action == "show_sources":
            if cmd.target and items:
                found = select_relevant(cmd.target, items, working_memory=self.working_memory, max_items=1)
                if found:
                    return self._research_reply(
                        f"Fontes de “{found[0].query}”.",
                        speak, transcript=transcript, sources=found[0].sources,
                    )
            links = self._recent_reply[2] if self._recent_reply and self._recent_reply[2] else (items[-1].sources if items else ())
            if not links:
                return self._research_reply("Não há fontes registradas para exibir.", speak, transcript=transcript)
            return self._research_reply("Fontes consultadas na resposta anterior.", speak, transcript=transcript, sources=links)
        return None

    def _sync_eviction_hints(self):
        protected: list[str] = []
        pending = self.working_memory.peek_clarification()
        if pending and pending.evidence_ids:
            protected.extend(pending.evidence_ids)
        for rec in self.working_memory.entities[-4:]:
            protected.extend(rec.research_ids)
        self.research_memory.set_context_hints(
            active_topic=self.working_memory.topic,
            protected_ids=protected,
        )

    def _remember_research(self, query, result, *, expected_epoch=None, topic="", entities=(), resolved_query=""):
        if expected_epoch is not None and expected_epoch != self._research_epoch:
            return
        if (self.config.followup_context and not self._cancelled() and result.sources
                and result.answer and not research.sensitive(query)
                and not result.answer.startswith("Encontrei resultados, mas não consegui gerar")):
            self._sync_eviction_hints()
            _, inferred_entity, _ = extract_query_metadata(query)
            eff_entities = tuple(entities) or ((inferred_entity,) if inferred_entity else ())
            eff_topic = topic or self.working_memory.topic
            research_id = self.research_memory.add(
                query,
                result.answer,
                result.sources,
                resolved_query=resolved_query,
                topic=eff_topic,
                entities=eff_entities,
            )
            if research_id:
                self.working_memory.prune_research_ids(set(self.research_memory.ids))
                self.working_memory.record_research(query, research_id, topic=eff_topic, entities=eff_entities)

    def _answer_from_evidence(self, question_text, selected_items, speak, transcript, *, intent="answer"):
        from panda.pages import references_valid
        from panda.vision_model import analyze

        if not isinstance(self.interpreter, OllamaInterpreter) or not self.interpreter.is_local():
            return self._research_reply("Selecione um modelo local para consultar pesquisas anteriores.",
                                        speak, transcript=transcript)
        complex_compare = intent == "compare" and len(selected_items) >= 2
        evidence, links = self.research_memory.evidence(
            selected_items,
            complex_compare=complex_compare,
            max_ctx_tokens=self.interpreter.num_ctx,
        )
        if not evidence:
            return self._research_reply("Os resultados anteriores não bastam. Qual assunto devo pesquisar?",
                                        speak, transcript=transcript)
        if self._cancelled():
            return self._stopped()
        self._set_state(AssistantState.INTERPRETING)
        try:
            instruction = (
                "Responda sobre os resultados anteriores. Preserve valores, "
                "moedas e datas. Cite as fontes com os números fornecidos entre colchetes. "
                "Se os dados forem parciais ou de uma pesquisa anterior, informe isso com clareza. "
                "Não invente dados nem URLs."
            )
            if complex_compare:
                instruction = (
                    "Compare de forma objetiva os resultados anteriores considerando todos os itens "
                    "fornecidos. Quando houver valores numéricos (preços, mensalidades, memória, potência), "
                    "compare diretamente os números e calcule a diferença quando fizer sentido, "
                    "preservando moedas, unidades e períodos (ex.: /mês). Cite as fontes com os números "
                    "fornecidos entre colchetes. Se algum item específico estiver sem preço ou sem o dado "
                    "pedido, diga exatamente qual item está faltando em vez de dar uma recusa genérica. "
                    "Não invente dados nem URLs."
                )
            question = question_text + "\n" + instruction
            text = analyze(self.interpreter, question, [], evidence, research=True,
                           profile=load_personality(self.config.data_dir))
        except RuntimeError as exc:
            return self._research_reply(str(exc), speak, transcript=transcript, status="execution_error")
        if not references_valid(text, len(links)):
            return self._research_reply("Os resultados anteriores não bastam. Qual assunto devo pesquisar?",
                                        speak, transcript=transcript)
        if complex_compare:
            ids = [item.id for item in selected_items if item.id]
            for idx in range(len(ids) - 1):
                self.working_memory.add_relation(ids[idx], ids[idx + 1], "compared_with")
                self.research_memory.mark_related(ids[idx], ids[idx + 1])
        return self._research_reply(text, speak, transcript=transcript, sources=links)

    def _apply_semantic_resolution(self, res, request, source, transcript, speak, search):
        self.working_memory.record_turn(
            request,
            intent=res.intent,
            resolved_request=res.resolved_request or request,
            entities=res.entities,
            aliases=res.aliases or None,
            topic=res.topic,
            objective=res.objective,
            attributes=res.attributes,
        )
        if res.intent in {"independent", "none"}:
            return None
        if res.intent == "clarify":
            question = res.clarification_question or "A qual pesquisa ou item você se refere?"
            self.working_memory.set_clarification(
                question,
                original_request=res.resolved_request or request,
                objective=res.objective or self.working_memory.objective,
                intent="search" if res.requires_new_research else "answer",
                options=res.clarification_options,
                entities=res.entities,
                evidence_ids=res.evidence_ids,
            )
            return self._research_reply(question, speak, transcript=transcript)
        if res.intent == "search" or res.requires_new_research:
            target_query = (res.resolved_request or request).strip()
            if not target_query:
                return None
            return self._research(
                research.SearchRequest(target_query, False, deep=bool(search and search.deep)),
                source, transcript, speak,
            )
        selected = self.research_memory.get_by_ids(res.evidence_ids)
        if not selected:
            known = [rec.name for rec in self.working_memory.entities if rec.research_ids][:4]
            question = (
                f"Sobre qual destas pesquisas você está perguntando: {', '.join(known)}?"
                if known else "A qual pesquisa anterior você se refere?"
            )
            self.working_memory.set_clarification(
                question,
                original_request=request,
                objective=self.working_memory.objective,
                intent=res.intent,
                options=known,
                entities=res.entities,
            )
            return self._research_reply(question, speak, transcript=transcript)
        return self._answer_from_evidence(
            res.resolved_request or request,
            selected,
            speak,
            transcript,
            intent=res.intent,
        )

    def _research_followup(self, request, source, transcript, speak, search):
        """Hybrid Layer 1 (local regex) + Layer 2 (semantic Ollama) with no action tools."""
        # Natural temporary memory management commands work even when memory is empty.
        mem_cmd = parse_memory_command(request)
        if mem_cmd is not None:
            return self._handle_memory_command(mem_cmd, speak, transcript)

        # Explicit freshness requests always bypass cached research reuse.
        if is_freshness_request(request):
            return None

        items = self.research_memory.items
        pending_semantic = self.working_memory.peek_clarification()
        if not items and pending_semantic is None:
            return None
        mode = re.sub(r"^(?:(?:ei|ok) )?panda ", "", normalize_phrase(request))
        if re.fullmatch(
            r"(?:panda )?(?:salva|salve|guarde|guarda|anote|anota) "
            r"(?:(?:a|essa|esta|o|esse|este) )?(?:comparacao|pesquisa|resumo|resultado|isso)"
            r"(?: (?:num|em um|no|como) (?:documento|arquivo|markdown|cofre|md))?(?: por favor)?", mode
        ):
            if not self._recent_reply or not self._recent_reply[2]:
                return self._research_reply("Qual resultado você quer salvar?", speak, transcript=transcript)
            _, answer, links = self._recent_reply
            try:
                draft = Draft(title="Resultado de pesquisa", summary=answer)
            except ValueError:
                return self._research_reply("Peça um resumo mais curto antes de salvar.", speak, transcript=transcript)
            saved = self._save_research(draft, "notes", links, speak)
            saved.transcript = transcript
            return saved

        # Semantic clarification reply (never authorizes sensitive ConfirmationGate actions).
        if pending_semantic is not None:
            if mode in {"cancelar", "cancela", "deixa pra la", "esquece"}:
                self.working_memory.pop_clarification()
                return self._research_reply("Certo, cancelei a pergunta pendente.", speak, transcript=transcript, status="cancelled")
            if isinstance(self.interpreter, OllamaInterpreter) and self.interpreter.is_local():
                sem = resolve_semantic(
                    self.interpreter, request, self.working_memory, items,
                    cancelled=self._cancelled,
                )
                if self._cancelled():
                    return self._stopped()
                self.working_memory.pop_clarification()
                if sem is not None:
                    return self._apply_semantic_resolution(sem, request, source, transcript, speak, search)
            else:
                self.working_memory.pop_clarification()
                if mode in {"nao", "não"}:
                    return self._research_reply("Tudo bem, podemos seguir para outro assunto.", speak, transcript=transcript)

        if not items:
            return None

        # Layer 1: fast deterministic resolution.
        ref = resolve_research(request, [item.query for item in items])
        # Avoid blindly comparing only the last 2 items when >2 researches are stored
        # and the user asked an open comparison/opinion question without naming positions.
        ambiguous_pair = (
            ref is not None
            and ref.kind == "answer"
            and len(ref.indices) == 2
            and len(items) > 2
            and not re.search(r"\b(?:ultim[oa]s?|primeir[oa]|segund[oa]|terceir[oa]|penultim[oa])\b", mode)
        )
        if ambiguous_pair and isinstance(self.interpreter, OllamaInterpreter) and self.interpreter.is_local():
            sem = resolve_semantic(
                self.interpreter, request, self.working_memory, items,
                cancelled=self._cancelled,
            )
            if self._cancelled():
                return self._stopped()
            if sem is not None:
                return self._apply_semantic_resolution(sem, request, source, transcript, speak, search)
        if ref is not None and ref.kind != "clarify":
            if ref.kind == "search":
                self.working_memory.record_turn(request, intent="search", resolved_request=ref.query)
                return self._research(research.SearchRequest(ref.query, False, deep=bool(search and search.deep)),
                                      source, transcript, speak)
            selected = [items[i] for i in ref.indices]
            self.working_memory.record_turn(request, intent="answer", resolved_request=ref.query)
            return self._answer_from_evidence(ref.query, selected, speak, transcript,
                                              intent="compare" if len(selected) >= 2 else "answer")

        # Layer 2: semantic resolution when Layer 1 returned None or clarify.
        should_semantic = (ref is not None and ref.kind == "clarify") or needs_semantic_resolution(
            request, self.working_memory
        )
        if should_semantic and isinstance(self.interpreter, OllamaInterpreter) and self.interpreter.is_local():
            sem = resolve_semantic(
                self.interpreter, request, self.working_memory, items,
                cancelled=self._cancelled,
            )
            if self._cancelled():
                return self._stopped()
            if sem is not None:
                return self._apply_semantic_resolution(sem, request, source, transcript, speak, search)

        if ref is not None and ref.kind == "clarify":
            self.working_memory.set_clarification(
                ref.query,
                original_request=request,
                objective=self.working_memory.objective,
                intent="search",
                options=[rec.name for rec in self.working_memory.entities][:4],
            )
            return self._research_reply(ref.query, speak, transcript=transcript)
        return None

    def _research_reply(self, message, speak, *, transcript=None, sources=(), status="reply"):
        if self._cancelled():
            return self._stopped()
        self._set_state(AssistantState.RESPONDING)
        self._speak_safely(spoken(message) if sources else message, speak=speak)
        self._set_state(AssistantState.IDLE)
        return PipelineResult(state=self.state, status=status, message=message,
                              transcript=transcript, sources=list(sources))

    def _research_prompt(self, action, arguments, prompt, source, transcript, speak):
        if self._cancelled():
            return self._stopped()
        pending = self.confirmation_gate.create(
            action_name=action, arguments=arguments, prompt=prompt,
            safety_level=SafetyLevel.MODERATE, source=source,
        )
        if action == research.READ_ACTION:
            pending.expires_at = pending.created_at + 300
        self._set_state(AssistantState.AWAITING_CONFIRMATION)
        self._speak_safely(prompt, speak=speak)
        return PipelineResult(state=self.state, status="awaiting_confirmation",
                              message=prompt, confirmation_prompt=prompt,
                              confirmation_label=("Ler resultados" if action == research.READ_ACTION
                                                  else "Abrir navegador"),
                              confirmation_token=pending.token, transcript=transcript)

    def _save_research(self, draft, kind, sources, speak):
        if self._cancelled():
            return self._stopped()
        try:
            path = save_document(self.config.data_dir, draft, sources, recipe=kind == "recipe")
        except (OSError, ValueError, RuntimeError):
            return self._research_reply("Não consegui salvar o documento no cofre.", speak, sources=sources)
        result = self._research_reply(draft.summary + " Salvei em Documentos no cofre.", speak, sources=sources)
        result.verification = "verified"
        result.message = f"{draft.summary}\n\nSalvo no cofre em Documentos/{path.name}"
        return result

    def _research(self, search, source, transcript, speak, *, offer_save=False):
        query = search.query
        if len(search.links) > 3 or any(research.sensitive(link) for link in search.links):
            return self._research_reply("Envie até três links públicos sem dados privados ou parâmetros.", speak)
        if len(query) > 350 or research.sensitive(query):
            return self._research_reply("Reformule a busca com termos curtos e sem dados pessoais.",
                                        speak, transcript=transcript)
        self._set_state(AssistantState.RESEARCH)
        research_epoch = self._research_epoch
        try:
            result = research.search(query, self.settings_repo.get("searxng_url", research.DEFAULT_URL),
                                     self.interpreter, self._cancelled, deep=search.deep, links=search.links,
                                     document=search.document)
        except research.SearchFailure as exc:
            engine = self.settings_repo.get_preferences().get("default_search_engine", "google")
            name, url = research.browser_search(query, engine)
            prompt = f"{exc} Posso pesquisar “{query}” no {name} pelo navegador padrão?"
            return self._research_prompt(research.BROWSER_ACTION, {"query": query, "url": url,
                                                                  "document": search.document},
                                         prompt, source, transcript, speak)
        self._remember_research(query, result, expected_epoch=research_epoch)
        if result.draft and search.document:
            if offer_save:
                if self._cancelled():
                    return self._stopped()
                prompt = "Quer que eu salve essa receita no cofre?"
                pending = self.confirmation_gate.create(
                    action_name="salvar_receita", source=source, prompt=prompt,
                    arguments={"draft": result.draft.model_dump(), "sources": result.sources},
                    safety_level=SafetyLevel.MODERATE)
                message = result.draft.summary + " " + prompt
                self._set_state(AssistantState.AWAITING_CONFIRMATION)
                self._speak_safely(message, speak=speak)
                return PipelineResult(state=self.state, status="awaiting_confirmation",
                                      message=message, confirmation_prompt=prompt, sources=result.sources,
                                      confirmation_token=pending.token, transcript=transcript)
            return self._save_research(result.draft, search.document, result.sources, speak)
        if result.blocked:
            from urllib.parse import urlsplit
            host = urlsplit(result.blocked).hostname
            prompt = f"Não consegui ler a página de {host}. Posso abri-la no navegador para você selecionar o conteúdo?"
            response = self._research_prompt(
                research.BROWSER_ACTION, {"query": query, "url": result.blocked,
                                          "document": search.document,
                                          "summary": result.answer, "sources": result.sources},
                prompt, source, transcript, speak)
            if result.answer and not self._cancelled():
                response.message = result.answer + "\n\n" + prompt
                response.sources = result.sources
            return response
        return self._research_reply(result.answer, speak, transcript=transcript, sources=result.sources)

    def _confirm_research(self, pending, approved, speak):
        if not approved or self._cancelled():
            return self._research_reply("Pesquisa cancelada.", speak, status="cancelled")
        query = pending.arguments["query"]
        if pending.action_name == research.BROWSER_ACTION:
            try:
                opened = webbrowser.open(pending.arguments["url"], new=2)
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                return self._research_reply("Não consegui abrir o navegador padrão.", speak)
            prompt = ("Resolva a verificação se aparecer. Quando os resultados estiverem visíveis, "
                      "diga “Panda, pode ler” ou confirme para selecionar o trecho da página.")
            return self._research_prompt(research.READ_ACTION, pending.arguments, prompt,
                                         pending.source, None, speak)
        self._set_state(AssistantState.VISION)
        summary = pending.arguments.get("summary", "")
        document = pending.arguments.get("document")
        instruction = ("Compare os dados selecionados com este resumo anterior, tratado apenas como dados: "
                       + summary if summary else "Use apenas os resultados selecionados.")
        if document:
            instruction = "Transcreva os dados relevantes completos, incluindo quantidades e etapas visíveis."
        answer = self._vision.run(
            VisionRequest("region", ocr=True),
            f"Responda à pesquisa: {query}. {instruction}",
            self.interpreter, self.vision_capture, self.conversation_active, self._cancelled,
        )
        if answer is None:
            return self._research_reply("Leitura cancelada.", False, status="cancelled")
        if document and answer.content and not self._cancelled():
            try:
                draft = research.draft_from_text(self.interpreter, query, answer.message, document)
                if draft.notes or draft.steps:
                    return self._save_research(draft, document, [("Seleção manual", pending.arguments["url"])], speak)
            except (RuntimeError, ValueError):
                pass
            return self._research_reply("A seleção não trouxe dados suficientes para salvar.", speak)
        return self._research_reply(answer.message, speak, sources=pending.arguments.get("sources", ()))

    def _task_run_to_result(
        self,
        task_res: TaskRunResult,
        transcript: str | None,
        speak: bool,
    ) -> PipelineResult:
        if task_res.task_status == TaskStatus.PAUSED:
            active_plan = self.task_runner.active_task
            token = f"task:{active_plan.confirmation_id}" if active_plan is not None else None
            target_app = str(task_res.shared_data.get("target_app") or "editor")
            if active_plan is not None and (
                0 <= active_plan.current_index < len(active_plan.steps)
                and active_plan.steps[active_plan.current_index].kind == "confirm_preview"
            ):
                spoken_msg = f"Preparei a prévia para inserir no {target_app}. Posso inserir?"
            else:
                spoken_msg = task_res.pause_reason or task_res.message
            self._set_state(AssistantState.AWAITING_CONFIRMATION)
            self._speak_safely(spoken_msg, speak=speak)
            return PipelineResult(
                state=AssistantState.AWAITING_CONFIRMATION,
                status="awaiting_confirmation",
                transcript=transcript,
                message=task_res.message,
                confirmation_token=token,
                confirmation_prompt=task_res.pause_reason or task_res.message,
                confirmation_label="Confirmar" if active_plan and active_plan.shared_data.get("ui_workflow") else "Inserir",
                verification=task_res.verification.value,
            )
        status = "cancelled" if task_res.task_status == TaskStatus.CANCELLED else "reply"
        if task_res.task_status == TaskStatus.FAILED:
            status = "execution_error"
        res = self._research_reply(task_res.message, speak, transcript=transcript, status=status)
        res.verification = task_res.verification.value
        return res

    def _task_focus_or_open_app(self, plan: TaskPlan, step: TaskStep) -> StepResult:
        target_app = str(step.params.get("target_app") or plan.shared_data.get("target_app") or "")
        focused = False
        if "focus_window" in self.registry:
            try:
                spec, validated = self.registry.validate_call("focus_window", {"app_name": target_app})
                res = spec.handler(validated)
                focused = bool(getattr(res, "success", False))
            except Exception as exc:
                logger.warning("Falha ao focar janela '%s': %s", target_app, exc)
        if not focused and "open_app" in self.registry:
            try:
                spec, validated = self.registry.validate_call("open_app", {"app_name": target_app})
                res = spec.handler(validated)
                if not getattr(res, "success", False):
                    logger.warning("open_app('%s') retornou falha: %s", target_app, getattr(res, "message", ""))
            except Exception as exc:
                logger.warning("Falha ao abrir aplicativo '%s': %s", target_app, exc)
        if callable(self.uia_observer):
            attempts = 5 if not focused else 1
            for attempt in range(attempts):
                ready = verification.verify_window_ready(
                    self.uia_observer,
                    expected_process=target_app,
                )
                if ready.status == verification.VerificationStatus.VERIFIED:
                    try:
                        snap = self.uia_observer()
                        plan.shared_data["target_hwnd"] = snap.hwnd
                    except Exception as exc:
                        logger.warning("Falha ao ler hwnd via UIA para '%s': %s", target_app, exc)
                    break
                if attempt + 1 < attempts:
                    time.sleep(0.3)
        return StepResult(output=target_app, message=f"Aplicativo alvo pronto: {target_app}.")

    def _task_insert_text(self, plan: TaskPlan, _step: TaskStep) -> StepResult:
        draft = str(plan.shared_data.get("draft_text") or "")
        target = plan.shared_data.get("target_descriptor")
        if target is None:
            try:
                target = writing_input.target()
            except RuntimeError as exc:
                return StepResult(
                    verification=verification.VerificationStatus.WAITING,
                    message=f"{exc} Coloque o cursor no campo do editor e diga 'continuar'.",
                    pause=True,
                    pause_reason=str(exc),
                )
        if self._cancelled() or self.task_runner.active_task is not plan:
            return StepResult(verification.VerificationStatus.FAILED, failed=True, message="Inserção cancelada.")
        try:
            verified = writing_input.insert(target, draft, original="")
        except RuntimeError as exc:
            return StepResult(
                verification=verification.VerificationStatus.WAITING,
                message=f"{exc} Coloque o cursor no campo do editor e diga 'continuar'.",
                pause=True,
                pause_reason=str(exc),
            )
        if verified is True:
            return StepResult(
                verification=verification.VerificationStatus.VERIFIED,
                output=True,
                message="Texto inserido e conferido no editor.",
            )
        if callable(self.uia_observer):
            if hasattr(target, "window") and target.window:
                expected_hwnd: int | None = int(target.window[0])
            elif isinstance(target, (tuple, list)) and target:
                expected_hwnd = int(target[0])
            else:
                expected_hwnd = None
            check = verification.verify_text_insertion(
                draft,
                self.uia_observer,
                expected_hwnd=expected_hwnd,
            )
            return StepResult(
                verification=check.status,
                output=verified,
                message=check.message,
            )
        return StepResult(
            verification=verification.VerificationStatus.SENT,
            output=verified,
            message="Enviei o texto ao editor. Confira o resultado.",
        )

    def _run_composite_task(
        self,
        composite: dict[str, str],
        goal: str,
        transcript: str | None,
        speak: bool,
    ) -> PipelineResult:
        self.task_runner.uia_observer = self.uia_observer

        def _handle_research(plan: TaskPlan, step: TaskStep) -> StepResult:
            query = str(step.params.get("query") or plan.shared_data.get("query") or "")
            if len(query) > 350 or research.sensitive(query):
                return StepResult(
                    verification=verification.VerificationStatus.FAILED,
                    message="A consulta contém dados sensíveis ou é longa demais.",
                    failed=True,
                )
            endpoint = self.settings_repo.get("searxng_url", research.DEFAULT_URL)
            try:
                result = research.search(
                    query,
                    endpoint,
                    self.interpreter,
                    self._cancelled,
                    deep=True,
                )
            except (research.SearchFailure, RuntimeError) as exc:
                return StepResult(
                    verification=verification.VerificationStatus.FAILED,
                    message=str(exc),
                    failed=True,
                )
            self._remember_research(query, result)
            plan.shared_data["research_summary"] = result.answer
            plan.shared_data["sources"] = list(result.sources)
            return StepResult(output=result.answer, message="Pesquisa concluída.")

        def _handle_prepare_text(plan: TaskPlan, step: TaskStep) -> StepResult:
            summary = str(plan.shared_data.get("research_summary") or "")
            query = str(plan.shared_data.get("query") or "")
            writing_prompt = str(step.params.get("writing_prompt") or f"Escreva um resumo organizado sobre {query}")
            draft = f"Resumo — {query}\n\n{summary}" if summary else f"Resumo sobre {query}."
            if summary and isinstance(self.interpreter, OllamaInterpreter) and self.interpreter.is_local():
                try:
                    req = writing.WritingRequest(instruction=writing_prompt, query=query)
                    generated = writing.generate(
                        self.interpreter,
                        req,
                        evidence=summary,
                        on_chunk=lambda chunk: None,
                        cancelled=self._cancelled,
                    )
                    if generated and generated.strip():
                        draft = generated.strip()
                except Exception as exc:
                    logger.warning("Fallback para resumo bruto da pesquisa ao preparar texto: %s", exc)
            plan.shared_data["draft_text"] = draft
            if self.on_writing_preview:
                try:
                    self.on_writing_preview(draft)
                except Exception:
                    pass
            return StepResult(output=draft, message="Prévia preparada.")

        def _handle_confirm_preview(plan: TaskPlan, _step: TaskStep) -> StepResult:
            draft = str(plan.shared_data.get("draft_text") or "")
            target_app = str(plan.shared_data.get("target_app") or "editor")
            msg = f"Preparei a prévia para inserir no {target_app}:\n\n{draft}\n\nPosso inserir?"
            return StepResult(
                verification=verification.VerificationStatus.WAITING,
                message=msg,
                pause=True,
                pause_reason="Aguardando confirmação da prévia.",
            )

        self.task_runner.register_handler("research", _handle_research)
        self.task_runner.register_handler("prepare_text", _handle_prepare_text)
        self.task_runner.register_handler("open_or_focus_app", self._task_focus_or_open_app)
        self.task_runner.register_handler("confirm_preview", _handle_confirm_preview)
        self.task_runner.register_handler("insert_text", self._task_insert_text)

        plan = build_research_write_plan(
            goal=goal,
            query=composite["query"],
            target_app=composite["target_app"],
            writing_prompt=composite["writing_prompt"],
        )
        task_res = self.task_runner.start(plan)
        return self._task_run_to_result(task_res, transcript, speak)

    def _run_vision_research(
        self,
        vr: dict[str, str],
        transcript: str | None,
        speak: bool,
    ) -> PipelineResult:
        if self.vision_capture is None:
            return self._research_reply(
                "Abra a interface da Panda para capturar a tela.",
                speak,
                transcript=transcript,
            )
        self._set_state(AssistantState.VISION)
        mode = f"screen:{vr['monitor_hint']}"
        images = []
        try:
            images = self.vision_capture(mode, vr["goal"])
            if not images or self._cancelled():
                return self._research_reply("Captura cancelada.", speak, transcript=transcript, status="cancelled")
            query = extract_screen_query(
                self.interpreter,
                images[0],
                kind=vr["kind"],
                user_text=vr["goal"],
            )
        except Exception as exc:
            return self._research_reply(
                f"Não consegui analisar a tela: {exc}",
                speak,
                transcript=transcript,
                status="execution_error",
            )
        finally:
            for im in images:
                try:
                    im.close()
                except Exception:
                    pass

        if not query:
            return self._research_reply(
                "Não consegui extrair uma consulta clara da tela. Tente aproximar ou recortar a área.",
                speak,
                transcript=transcript,
            )

        if research.sensitive(query):
            prompt = (
                f"A consulta extraída da tela pode conter informação sensível:\n\n"
                f"\"{query}\"\n\nDeseja pesquisar esse texto?"
            )
            return self._research_prompt(
                "pesquisar_tela_sensivel",
                {"query": query},
                prompt,
                "voice" if transcript else "text",
                transcript,
                speak,
            )

        return self._execute_vision_search(query, transcript, speak)

    def _execute_vision_search(
        self,
        query: str,
        transcript: str | None,
        speak: bool,
    ) -> PipelineResult:
        self._set_state(AssistantState.RESEARCH)
        endpoint = self.settings_repo.get("searxng_url", research.DEFAULT_URL)
        try:
            result = research.search(
                query,
                endpoint,
                self.interpreter,
                self._cancelled,
                deep=False,
            )
        except (research.SearchFailure, RuntimeError) as exc:
            return self._research_reply(
                f"Não consegui concluir a pesquisa para '{query}': {exc}",
                speak,
                transcript=transcript,
                status="execution_error",
            )
        self._remember_research(query, result)
        return self._research_reply(
            result.answer,
            speak,
            transcript=transcript,
            sources=result.sources,
        )

    def _run_open_and_write_task(
        self,
        parsed: dict[str, str],
        goal: str,
        transcript: str | None,
        speak: bool,
    ) -> PipelineResult:
        self.task_runner.uia_observer = self.uia_observer
        raw_text = parsed["text"]
        draft_text = raw_text

        # Bug 6: distinguir digitação literal vs. pedido de criação (ex.: "escreva uma poesia")
        is_literal = bool(
            re.search(r"\b(?:digit[ae]|coloqu[ea]|coloca|anot[ea]|inser[ea])\b", goal, re.IGNORECASE)
        )
        req = None if is_literal else writing.parse_request(goal)
        if req is None and not is_literal:
            req = writing.parse_request(f"escreva {raw_text}")
        if req is not None:
            try:
                draft_text = writing.generate(
                    self.interpreter,
                    req,
                    on_chunk=lambda chunk: None,
                    cancelled=self._cancelled,
                ).strip()
            except Exception as exc:
                return self._research_reply(
                    f"Não consegui gerar o texto antes de abrir o {parsed['target_app']}: {exc}",
                    speak,
                    transcript=transcript,
                    status="execution_error",
                )

        def _handle_confirm_preview(plan: TaskPlan, _step: TaskStep) -> StepResult:
            draft = str(plan.shared_data.get("draft_text") or "")
            target_app = str(plan.shared_data.get("target_app") or "editor")
            if self.on_writing_preview:
                try:
                    self.on_writing_preview(draft)
                except Exception:
                    pass
            msg = f"Preparei a prévia para inserir no {target_app}:\n\n{draft}\n\nPosso inserir?"
            return StepResult(
                verification=verification.VerificationStatus.WAITING,
                message=msg,
                pause=True,
                pause_reason="Aguardando confirmação da prévia.",
            )

        self.task_runner.register_handler("open_or_focus_app", self._task_focus_or_open_app)
        self.task_runner.register_handler("confirm_preview", _handle_confirm_preview)
        self.task_runner.register_handler("insert_text", self._task_insert_text)

        plan = build_open_and_write_plan(
            goal=goal,
            target_app=parsed["target_app"],
            draft_text=draft_text,
        )
        task_res = self.task_runner.start(plan)
        return self._task_run_to_result(task_res, transcript, speak)

    @_session_turn
    def confirm_pending(
        self,
        token: str,
        approved: bool,
        speak: bool = True,
    ) -> PipelineResult:
        """Approve or reject a pending confirmation identified by `token`."""
        if token.startswith("task:"):
            active_plan = self.task_runner.active_task
            expected_token = f"task:{active_plan.confirmation_id}" if active_plan is not None else None
            if active_plan is None or active_plan.status != TaskStatus.PAUSED or token != expected_token:
                msg = "Não há tarefa pausada correspondente a esta confirmação."
                self._set_state(AssistantState.IDLE)
                return PipelineResult(state=AssistantState.IDLE, status="cancelled", message=msg)
            self.task_runner.uia_observer = self.uia_observer
            task_res = self.task_runner.resume(approved=approved)
            return self._task_run_to_result(task_res, None, speak)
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

        if pending.action_name == "pesquisar_tela_sensivel":
            if not approved or self._cancelled():
                return self._research_reply("Pesquisa cancelada.", speak, status="cancelled")
            return self._execute_vision_search(str(pending.arguments["query"]), None, speak)

        if pending.action_name == "inserir_rascunho":
            if not approved or self._cancelled():
                return self._research_reply("Rascunho descartado.", speak, status="cancelled")
            args = pending.arguments
            try:
                self._last_insertion = None
                verified = writing_input.insert(args["target"], args["draft"], original=args["original"])
            except RuntimeError as exc:
                result = self._research_reply(str(exc), speak, status="cancelled")
                result.verification = "failed"
                return result
            self._last_insertion = verification.receipt(args["draft"])
            confirmed = verified is True
            message = "Conferi o texto no editor." if confirmed else "Enviei o texto. Confira no editor."
            outcome_label = "verified" if confirmed else "sent"
            if not confirmed and callable(self.uia_observer):
                target = args.get("target")
                expected_hwnd = int(target[0]) if target else None
                check_outcome = verification.verify_text_insertion(
                    args["draft"],
                    self.uia_observer,
                    expected_hwnd=expected_hwnd,
                )
                if check_outcome.status in {
                    verification.VerificationStatus.VERIFIED,
                    verification.VerificationStatus.INCONCLUSIVE,
                }:
                    outcome_label = check_outcome.status.value
                    message = check_outcome.message
            result = self._research_reply(message, speak, sources=args["sources"])
            result.verification = outcome_label
            return result
        if pending.action_name == "salvar_receita":
            if not approved:
                return self._research_reply("Tudo bem.", speak, status="cancelled")
            draft = research.Draft.model_validate(pending.arguments["draft"])
            return self._save_research(draft, "recipe", pending.arguments["sources"], speak)
        if pending.action_name == "entrada_teclado":
            if not approved or self._cancelled():
                return self._research_reply("Entrada cancelada.", speak, status="cancelled")
            args = pending.arguments
            if args["kind"] == "dictate":
                if desktop_input.active_target() != args["target"]:
                    return self._research_reply("A janela mudou. Ditado cancelado.", speak)
                self.start_conversation()
                self._dictation_target = args["target"]
                self.smart_dictating = args.get("smart", False)
                self._private_session = True
                notice = "Ditado inteligente ativo." if self.smart_dictating else "Ditado ativo."
                return self._research_reply(notice + " Diga parar ditado para terminar.", speak)
            try:
                desktop_input.send_input(desktop_input.InputRequest(args["kind"], args["value"]), args["target"])
            except RuntimeError as exc:
                return self._research_reply(str(exc), speak, status="cancelled")
            result = self._research_reply("Pronto.", speak)
            result.verification = "sent"
            return result
        if pending.action_name in {research.BROWSER_ACTION, research.READ_ACTION}:
            return self._confirm_research(pending, approved, speak)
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
            if spec.name in {"remember_info", "recall_memories", "forget_memory"} and (
                getattr(self._turn, "private", False) or not isinstance(self.interpreter, OllamaInterpreter)
                or not self.interpreter.is_local()
            ):
                raise ActionValidationError("Memórias exigem um modelo local e uma conversa não temporária.")
            if spec.category == "ui_universal":
                raise ActionValidationError("Use 'automatize' na janela ativa para validar o destino.")
            if (spec.category == "inspection" and isinstance(self.interpreter, OllamaInterpreter)
                    and not self.interpreter.is_local()):
                raise ActionValidationError("As consultas ao computador exigem um modelo local.")
            queue.append((spec, validated_args, call))
        return queue

    @staticmethod
    def _format_confirmation_prompt(spec: ActionSpec, validated_args: BaseModel) -> str:
        if spec.name == "close_app" and validated_args.force:
            return (f"Encerrar {validated_args.app_name} à força? "
                    "Alterações não salvas podem ser perdidas.")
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
            if spec.name == "close_app" and not skip_first_confirmation:
                needs_confirm = validated_args.force or (needs_confirm and self.config.confirm_close_app)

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
                    "verified": action_result.verified,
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
        self._speak_safely(spoken(final_message) if inspections else final_message, speak=speak)
        self._set_state(AssistantState.IDLE)

        return PipelineResult(
            state=AssistantState.IDLE,
            status="success",
            transcript=transcript,
            message=final_message,
            history_id=history_id,
            actions_executed=exec_actions,
            verification="verified" if records and all(r.get("verified") for r in records) else "sent",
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
