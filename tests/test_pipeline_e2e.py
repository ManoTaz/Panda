"""End-to-end tests for PandaOrchestrator pipeline, state machine, confirmation, routines, and history."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from panda.actions.core_actions import register_core_actions
from panda.ai.ollama_client import OllamaInterpreter
from panda.audio.capture import BufferCapture
from panda.config import PandaConfig
from panda.core.orchestrator import AssistantState, PandaOrchestrator
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel, ToolCall
from panda.registry.security import ConfirmationGate
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.stt.faster_whisper_stt import MockSTTEngine
from panda.tts.base import NullTTSEngine, TTSResult, TTSUnavailableError, TextToSpeechEngine


class _RecordingTTS(TextToSpeechEngine):
    def __init__(self, *, fail: bool = False) -> None:
        self.spoken_texts: list[str] = []
        self.fail = fail

    def speak(self, text: str) -> TTSResult:
        if self.fail:
            raise TTSUnavailableError("Dispositivo de áudio indisponível")
        self.spoken_texts.append(text)
        return TTSResult(spoken=True, backend="mock", text=text, duration_ms=10)


class _EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _NoteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


def _make_orchestrator(
    *,
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    confirmation_gate: ConfirmationGate,
    ollama_responses: list[dict[str, Any]],
    audio_capture: BufferCapture | None = None,
    stt_engine: MockSTTEngine | None = None,
    tts_engine: TextToSpeechEngine | None = None,
    silent_mode: bool = False,
) -> tuple[PandaOrchestrator, list[AssistantState]]:
    states: list[AssistantState] = []

    def transport_handler(_request: httpx.Request) -> httpx.Response:
        payload = ollama_responses.pop(0)
        return httpx.Response(200, json=payload)

    interpreter = OllamaInterpreter(
        base_url=panda_config.ollama_base_url,
        model=panda_config.ollama_model,
        transport=httpx.MockTransport(transport_handler),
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
        interpreter=interpreter,
        audio_capture=audio_capture or BufferCapture(),
        stt_engine=stt_engine or MockSTTEngine(),
        tts_engine=tts_engine or NullTTSEngine(),
        state_listener=states.append,
        silent_mode=silent_mode,
    )
    return orchestrator, states


def test_e2e_direct_success_voice_and_text_core_actions(
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    core_registry: FunctionRegistry,
    confirmation_gate: ConfirmationGate,
    sample_wav_bytes: bytes,
) -> None:
    audio = BufferCapture(sample_wav_bytes)
    stt = MockSTTEngine(["Que horas são?"])
    tts = _RecordingTTS()

    ollama_queue = [
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "get_datetime", "arguments": {}}}],
            }
        },
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "get_assistant_info", "arguments": {}}}],
            }
        },
    ]

    orchestrator, states = _make_orchestrator(
        panda_config=panda_config,
        db_manager=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=core_registry,
        confirmation_gate=confirmation_gate,
        ollama_responses=ollama_queue,
        audio_capture=audio,
        stt_engine=stt,
        tts_engine=tts,
    )

    voice_res = orchestrator.process_voice_once(speak=True)
    assert voice_res.status == "success"
    assert voice_res.state == AssistantState.IDLE
    assert voice_res.transcript == "Que horas são?"
    assert voice_res.actions_executed == ["get_datetime"]
    assert "Agora são" in voice_res.message
    assert states == [
        AssistantState.LISTENING,
        AssistantState.TRANSCRIBING,
        AssistantState.INTERPRETING,
        AssistantState.EXECUTING,
        AssistantState.RESPONDING,
        AssistantState.IDLE,
    ]
    assert len(tts.spoken_texts) == 1

    text_res = orchestrator.process_text("Sobre o Panda", source="text", speak=True)
    assert text_res.status == "success"
    assert text_res.actions_executed == ["get_assistant_info"]
    assert "Panda versão" in text_res.message

    entries = history_repo.list_recent()
    assert len(entries) == 2
    voice_entry = history_repo.get_by_id(voice_res.history_id)
    assert voice_entry is not None
    assert voice_entry.source == "voice"
    assert voice_entry.transcript == "Que horas são?"
    assert voice_entry.status == "success"


def test_e2e_clarification_followed_by_user_answer(
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    core_registry: FunctionRegistry,
    confirmation_gate: ConfirmationGate,
) -> None:
    seen_user_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_user_prompts.append(body["messages"][-1]["content"])
        if len(seen_user_prompts) == 1:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "kind": "clarification",
                                "question": "Você quer ver a hora com segundos?",
                                "options": ["Com segundos", "Sem segundos"],
                                "missing_slots": ["include_seconds"],
                            },
                            ensure_ascii=False,
                        ),
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "get_datetime",
                                "arguments": {"include_seconds": True},
                            }
                        }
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
        registry=core_registry,
        confirmation_gate=confirmation_gate,
        interpreter=OllamaInterpreter(transport=httpx.MockTransport(handler)),
        audio_capture=BufferCapture(),
        stt_engine=MockSTTEngine(),
        tts_engine=NullTTSEngine(),
    )

    step1 = orchestrator.process_text("Me fala a hora exata")
    assert step1.state == AssistantState.AWAITING_CLARIFICATION
    assert step1.status == "awaiting_clarification"
    assert step1.clarification_question == "Você quer ver a hora com segundos?"
    assert step1.clarification_options == ["Com segundos", "Sem segundos"]

    step2 = orchestrator.process_text("Com segundos")
    assert step2.state == AssistantState.IDLE
    assert step2.status == "success"
    assert step2.actions_executed == ["get_datetime"]
    assert "Resposta do usuário: Com segundos" in seen_user_prompts[1]

    entry = history_repo.get_by_id(step2.history_id)
    assert entry is not None
    assert entry.raw_input == "Me fala a hora exata -> Com segundos"


def test_e2e_destructive_confirmation_approved_and_rejected(
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    confirmation_gate: ConfirmationGate,
) -> None:
    executed_count = [0]

    def destructive_handler(_args: _EmptyArgs) -> ActionResult:
        executed_count[0] += 1
        return ActionResult(success=True, message="Reiniciando o sistema.")

    registry.register(
        name="restart_computer",
        description="Reinicia o computador.",
        args_model=_EmptyArgs,
        handler=destructive_handler,
        safety_level=SafetyLevel.DESTRUCTIVE,
        category="system",
    )

    ollama_queue = [
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "restart_computer", "arguments": {}}}],
            }
        },
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "restart_computer", "arguments": {}}}],
            }
        },
    ]

    orchestrator, _ = _make_orchestrator(
        panda_config=panda_config,
        db_manager=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        confirmation_gate=confirmation_gate,
        ollama_responses=ollama_queue,
    )

    # 1. Approval with "sim"
    awaiting1 = orchestrator.process_text("Reiniciar o computador")
    assert awaiting1.state == AssistantState.AWAITING_CONFIRMATION
    assert awaiting1.status == "awaiting_confirmation"
    assert awaiting1.confirmation_token is not None
    assert executed_count[0] == 0

    approved_res = orchestrator.process_text("sim")
    assert approved_res.state == AssistantState.IDLE
    assert approved_res.status == "success"
    assert approved_res.actions_executed == ["restart_computer"]
    assert executed_count[0] == 1

    approved_hist = history_repo.get_by_id(approved_res.history_id)
    assert approved_hist is not None
    assert approved_hist.status == "success"
    assert approved_hist.confirmation_state == "approved"

    # 2. Rejection with "não"
    awaiting2 = orchestrator.process_text("Reiniciar novamente")
    assert awaiting2.state == AssistantState.AWAITING_CONFIRMATION

    rejected_res = orchestrator.process_text("não")
    assert rejected_res.state == AssistantState.IDLE
    assert rejected_res.status == "cancelled"
    assert executed_count[0] == 1  # handler was NOT called

    rejected_hist = history_repo.get_by_id(rejected_res.history_id)
    assert rejected_hist is not None
    assert rejected_hist.status == "cancelled"
    assert rejected_hist.confirmation_state == "rejected"


def test_e2e_multistep_follow_up_routine_pauses_at_destructive_and_resumes(
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    confirmation_gate: ConfirmationGate,
) -> None:
    execution_log: list[str] = []

    def step_safe(args: _NoteArgs) -> ActionResult:
        execution_log.append(f"safe:{args.text}")
        return ActionResult(
            success=True,
            message=f"Passo seguro {args.text}.",
            context_updates={"last_note": args.text},
        )

    def step_destructive(_args: _EmptyArgs) -> ActionResult:
        execution_log.append("destructive")
        return ActionResult(success=True, message="Passo destrutivo concluído.")

    def run_routine(_args: _EmptyArgs) -> ActionResult:
        execution_log.append("run_routine")
        return ActionResult(
            success=True,
            message="Iniciando rotina.",
            follow_up_calls=[
                ToolCall(name="safe_step", arguments={"text": "um"}),
                ToolCall(name="destructive_step", arguments={}),
                ToolCall(name="safe_step", arguments={"text": "dois"}),
            ],
        )

    registry.register(
        name="safe_step",
        description="Safe step",
        args_model=_NoteArgs,
        handler=step_safe,
        safety_level=SafetyLevel.SAFE,
    )
    registry.register(
        name="destructive_step",
        description="Destructive step",
        args_model=_EmptyArgs,
        handler=step_destructive,
        safety_level=SafetyLevel.DESTRUCTIVE,
    )
    registry.register(
        name="run_routine",
        description="Run routine",
        args_model=_EmptyArgs,
        handler=run_routine,
        safety_level=SafetyLevel.SAFE,
    )

    orchestrator, _ = _make_orchestrator(
        panda_config=panda_config,
        db_manager=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        confirmation_gate=confirmation_gate,
        ollama_responses=[
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "run_routine", "arguments": {}}}],
                }
            }
        ],
    )

    paused = orchestrator.process_text("Iniciar rotina")
    assert paused.state == AssistantState.AWAITING_CONFIRMATION
    assert paused.status == "awaiting_confirmation"
    assert execution_log == ["run_routine", "safe:um"]
    assert paused.actions_executed == ["run_routine", "safe_step"]

    resumed = orchestrator.process_text("sim")
    assert resumed.state == AssistantState.IDLE
    assert resumed.status == "success"
    assert execution_log == ["run_routine", "safe:um", "destructive", "safe:dois"]
    assert resumed.actions_executed == [
        "run_routine",
        "safe_step",
        "destructive_step",
        "safe_step",
    ]
    assert orchestrator.context_window.get_entities()["last_note"] == "dois"


def test_e2e_tts_error_isolation_silent_mode_and_reload_settings(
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
    register_core_actions(registry, action_deps)

    # 1. Failing TTS never fails the pipeline
    failing_tts = _RecordingTTS(fail=True)
    orchestrator_fail_tts, _ = _make_orchestrator(
        panda_config=panda_config,
        db_manager=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        confirmation_gate=confirmation_gate,
        ollama_responses=[
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "get_datetime", "arguments": {}}}],
                }
            }
        ],
        tts_engine=failing_tts,
    )
    res_fail_tts = orchestrator_fail_tts.process_text("Que horas são?", speak=True)
    assert res_fail_tts.status == "success"
    assert res_fail_tts.error_message is None

    # 2. silent_mode suppresses TTS and reload_settings updates config & adapters
    recording_tts = _RecordingTTS(fail=False)
    orchestrator_silent, _ = _make_orchestrator(
        panda_config=panda_config,
        db_manager=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        confirmation_gate=confirmation_gate,
        ollama_responses=[
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "get_datetime", "arguments": {}}}],
                }
            },
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "get_datetime", "arguments": {}}}],
                }
            },
        ],
        tts_engine=recording_tts,
        silent_mode=True,
    )

    assert orchestrator_silent.silent_mode is True
    res_silent = orchestrator_silent.process_text("Que horas são?", speak=True)
    assert res_silent.status == "success"
    assert recording_tts.spoken_texts == []

    assert orchestrator_silent.toggle_silent_mode() is False
    res_spoken = orchestrator_silent.process_text("Que horas são?", speak=True)
    assert res_spoken.status == "success"
    assert len(recording_tts.spoken_texts) == 1

    # Persist settings override and call reload_settings()
    settings_repo.set_many(
        {
            "ollama_model": "qwen2.5:14b",
            "ollama_base_url": "http://127.0.0.1:11435",
            "confirmation_ttl_seconds": 120,
            "tts_backend": "none",
        }
    )
    updated_cfg = orchestrator_silent.reload_settings()
    assert updated_cfg.ollama_model == "qwen2.5:14b"
    assert updated_cfg.ollama_base_url == "http://127.0.0.1:11435"
    assert orchestrator_silent.confirmation_gate.ttl_seconds == 120
    assert isinstance(orchestrator_silent.tts_engine, NullTTSEngine)


def test_e2e_expired_confirmation_and_preference_context_propagation(
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
) -> None:
    now = [1000.0]
    gate = ConfirmationGate(ttl_seconds=10, clock=lambda: now[0])
    settings_repo.set("default_music_service", "local")
    panda_config.confirmation_ttl_seconds = 10

    class _PlayArgs(BaseModel):
        model_config = ConfigDict(extra="forbid")
        query: str

    registry.register(
        name="play_music",
        description="Toca música",
        args_model=_PlayArgs,
        handler=lambda a: ActionResult(
            success=True,
            message=f"Tocando {a.query}",
            context_updates={"last_music_query": a.query},
        ),
        safety_level=SafetyLevel.SAFE,
    )
    registry.register(
        name="shutdown_computer",
        description="Desliga PC",
        args_model=_EmptyArgs,
        handler=lambda _a: ActionResult(success=True, message="Desligando"),
        safety_level=SafetyLevel.DESTRUCTIVE,
    )

    seen_system_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_system_prompts.append(body["messages"][0]["content"])
        if len(seen_system_prompts) == 1:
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
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "shutdown_computer", "arguments": {}}}],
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
        confirmation_gate=gate,
        interpreter=OllamaInterpreter(transport=httpx.MockTransport(handler)),
        audio_capture=BufferCapture(),
        stt_engine=MockSTTEngine(),
        tts_engine=NullTTSEngine(),
    )

    music_res = orchestrator.process_text("Coloca Everlong pra tocar aí")
    assert music_res.status == "success"
    assert "default_music_service): local" in seen_system_prompts[0]
    assert orchestrator.context_window.get_entities()["last_music_query"] == "Everlong"

    awaiting = orchestrator.process_text("Desligar computador")
    assert awaiting.state == AssistantState.AWAITING_CONFIRMATION
    assert '"last_music_query": "Everlong"' in seen_system_prompts[1]

    # Advance clock past TTL (10s) and send "sim"
    now[0] = 1020.0
    expired_res = orchestrator.process_text("sim")
    assert expired_res.state == AssistantState.IDLE
    assert expired_res.status == "cancelled"
    assert "expirou" in expired_res.message.lower()

    hist = history_repo.get_by_id(awaiting.history_id)
    assert hist is not None
    assert hist.status == "cancelled"
    assert hist.confirmation_state == "expired"


def test_e2e_reload_settings_syncs_action_deps_and_confirm_pending_expired_mismatch(
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
) -> None:
    now = [2000.0]
    panda_config.confirmation_ttl_seconds = 10
    gate = ConfirmationGate(ttl_seconds=10, clock=lambda: now[0])
    action_deps.confirmation_gate = gate
    register_core_actions(registry, action_deps)
    registry.register(
        name="wipe_data",
        description="Destructive",
        args_model=_EmptyArgs,
        handler=lambda _a: ActionResult(success=True, message="Feito"),
        safety_level=SafetyLevel.DESTRUCTIVE,
    )

    queued = [
        {"function": {"name": "get_assistant_info", "arguments": {}}},
        {"function": {"name": "wipe_data", "arguments": {}}},
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        call = queued.pop(0)
        return httpx.Response(
            200,
            json={"message": {"role": "assistant", "content": "", "tool_calls": [call]}},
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
        confirmation_gate=gate,
        interpreter=OllamaInterpreter(transport=httpx.MockTransport(handler)),
        audio_capture=BufferCapture(),
        stt_engine=MockSTTEngine(),
        tts_engine=NullTTSEngine(),
        action_deps=action_deps,
    )

    # Update ollama_model and call reload_settings() -> get_assistant_info reflects it immediately
    settings_repo.set("ollama_model", "mistral:7b")
    orchestrator.reload_settings()
    assert action_deps.config.ollama_model == "mistral:7b"

    info_res = orchestrator.process_text("Sobre o assistente")
    assert info_res.status == "success"
    assert "mistral:7b" in info_res.message

    # Trigger pending confirmation, expire TTL, then call confirm_pending with mismatched token
    awaiting = orchestrator.process_text("Apagar dados")
    assert awaiting.state == AssistantState.AWAITING_CONFIRMATION
    assert awaiting.confirmation_token in orchestrator._pending_exec_meta

    now[0] = 2020.0
    mismatch_res = orchestrator.confirm_pending("wrong-token", approved=True)
    assert mismatch_res.state == AssistantState.IDLE
    assert mismatch_res.status == "cancelled"
    assert awaiting.confirmation_token not in orchestrator._pending_exec_meta

    hist = history_repo.get_by_id(awaiting.history_id)
    assert hist is not None
    assert hist.status == "cancelled"
    assert hist.confirmation_state == "expired"


