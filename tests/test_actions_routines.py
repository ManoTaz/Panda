"""Black-box unit and orchestrator tests for multi-action routines."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from panda.actions.routines import register_routines_actions
from panda.ai.ollama_client import OllamaInterpreter
from panda.audio.capture import BufferCapture
from panda.config import PandaConfig
from panda.core.orchestrator import AssistantState, PandaOrchestrator
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.registry.security import ConfirmationGate
from panda.storage.database import DatabaseManager
from panda.storage.models import Routine, RoutineStep
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.stt.faster_whisper_stt import MockSTTEngine
from panda.tts.base import NullTTSEngine


class _MsgArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str


class _EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def test_list_routines_and_trigger_phrase_matching(
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    routines_repo: RoutinesRepo,
) -> None:
    events: list[str] = []
    registry.register(
        name="step_alpha",
        description="Step alpha",
        args_model=_MsgArgs,
        handler=lambda a: events.append(a.label) or ActionResult(success=True, message=a.label),
    )
    register_routines_actions(registry, action_deps)

    routines_repo.add_or_update(
        Routine(
            name="Modo Trabalho",
            description="Prepara ambiente",
            trigger_phrases=["Iniciar modo trabalho", "hora de trabalhar"],
            steps=[RoutineStep(action_name="step_alpha", arguments={"label": "vscode"})],
            enabled=True,
        )
    )
    routines_repo.add_or_update(
        Routine(
            name="Rotina Inativa",
            trigger_phrases=["inativa"],
            steps=[RoutineStep(action_name="step_alpha", arguments={"label": "x"})],
            enabled=False,
        )
    )

    list_res = registry.get("list_routines").handler(
        registry.validate_call("list_routines", {})[1]
    )
    assert list_res.success is True
    assert len(list_res.data["routines"]) == 1
    assert list_res.data["routines"][0]["name"] == "Modo Trabalho"

    run_res = registry.get("run_routine").handler(
        registry.validate_call("run_routine", {"routine_name": "iniciar modo trabalho"})[1]
    )
    assert run_res.success is True
    assert len(run_res.follow_up_calls) == 1
    assert run_res.follow_up_calls[0].name == "step_alpha"
    assert run_res.context_updates == {"last_routine": "Modo Trabalho"}

    disabled_res = registry.get("run_routine").handler(
        registry.validate_call("run_routine", {"routine_name": "inativa"})[1]
    )
    assert disabled_res.success is False
    assert disabled_res.error_code == "routine_disabled"


def test_routine_sequential_execution_pauses_at_destructive_step_and_resumes(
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
    exec_trace: list[str] = []

    registry.register(
        name="prep_step",
        description="Safe prep",
        args_model=_MsgArgs,
        handler=lambda a: exec_trace.append(f"prep:{a.label}")
        or ActionResult(success=True, message=f"Prep {a.label}."),
        safety_level=SafetyLevel.SAFE,
    )
    registry.register(
        name="danger_step",
        description="Destructive step",
        args_model=_EmptyArgs,
        handler=lambda _a: exec_trace.append("danger")
        or ActionResult(success=True, message="Danger ok."),
        safety_level=SafetyLevel.DESTRUCTIVE,
        requires_confirmation=True,
    )
    registry.register(
        name="finish_step",
        description="Safe finish",
        args_model=_MsgArgs,
        handler=lambda a: exec_trace.append(f"finish:{a.label}")
        or ActionResult(success=True, message=f"Finish {a.label}."),
        safety_level=SafetyLevel.SAFE,
    )
    register_routines_actions(registry, action_deps)

    routines_repo.add_or_update(
        Routine(
            name="Modo Trabalho",
            trigger_phrases=["Iniciar modo trabalho"],
            steps=[
                RoutineStep(action_name="prep_step", arguments={"label": "abrir"}),
                RoutineStep(action_name="danger_step", arguments={}),
                RoutineStep(action_name="finish_step", arguments={"label": "pronto"}),
            ],
            enabled=True,
        )
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "run_routine",
                                "arguments": {"routine_name": "Iniciar modo trabalho"},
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
        registry=registry,
        confirmation_gate=confirmation_gate,
        interpreter=OllamaInterpreter(transport=httpx.MockTransport(handler)),
        audio_capture=BufferCapture(),
        stt_engine=MockSTTEngine(),
        tts_engine=NullTTSEngine(),
    )

    paused = orchestrator.process_text("Iniciar modo trabalho")
    assert paused.state == AssistantState.AWAITING_CONFIRMATION
    assert paused.status == "awaiting_confirmation"
    assert exec_trace == ["prep:abrir"]

    resumed = orchestrator.process_text("sim")
    assert resumed.state == AssistantState.IDLE
    assert resumed.status == "success"
    assert exec_trace == ["prep:abrir", "danger", "finish:pronto"]
    assert resumed.actions_executed == [
        "run_routine",
        "prep_step",
        "danger_step",
        "finish_step",
    ]


def test_routine_continue_on_error_and_indirect_cycle_detection(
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
    exec_trace: list[str] = []

    registry.register(
        name="failing_step",
        description="Always fails",
        args_model=_MsgArgs,
        handler=lambda a: exec_trace.append(f"fail:{a.label}")
        or ActionResult(success=False, error_code="step_boom", message=f"Falha em {a.label}."),
        safety_level=SafetyLevel.SAFE,
    )
    registry.register(
        name="after_fail_step",
        description="Runs after failing step",
        args_model=_MsgArgs,
        handler=lambda a: exec_trace.append(f"after:{a.label}")
        or ActionResult(success=True, message=f"Concluiu {a.label}."),
        safety_level=SafetyLevel.SAFE,
    )
    register_routines_actions(registry, action_deps)

    # 1. Routine with continue_on_error=True on a failing step
    routines_repo.add_or_update(
        Routine(
            name="Rotina Tolerante",
            trigger_phrases=["rotina tolerante"],
            steps=[
                RoutineStep(
                    action_name="failing_step",
                    arguments={"label": "passo1"},
                    continue_on_error=True,
                ),
                RoutineStep(
                    action_name="after_fail_step",
                    arguments={"label": "passo2"},
                ),
            ],
            enabled=True,
        )
    )

    # 2. Indirect cycle: Ciclo A -> run_routine("Ciclo B") -> run_routine("Ciclo A")
    routines_repo.add_or_update(
        Routine(
            name="Ciclo A",
            steps=[RoutineStep(action_name="run_routine", arguments={"routine_name": "Ciclo B"})],
            enabled=True,
        )
    )
    routines_repo.add_or_update(
        Routine(
            name="Ciclo B",
            steps=[RoutineStep(action_name="run_routine", arguments={"routine_name": "Ciclo A"})],
            enabled=True,
        )
    )

    # Direct check on indirect cycle
    cycle_res = registry.get("run_routine").handler(
        registry.validate_call("run_routine", {"routine_name": "Ciclo A"})[1]
    )
    assert cycle_res.success is False
    assert cycle_res.error_code == "routine_cycle"
    assert "Ciclo A" in cycle_res.message and "Ciclo B" in cycle_res.message

    queued_calls = [
        {"function": {"name": "run_routine", "arguments": {"routine_name": "Rotina Tolerante"}}},
        {"function": {"name": "run_routine", "arguments": {"routine_name": "Ciclo A"}}},
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        call = queued_calls.pop(0)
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
        confirmation_gate=confirmation_gate,
        interpreter=OllamaInterpreter(transport=httpx.MockTransport(handler)),
        audio_capture=BufferCapture(),
        stt_engine=MockSTTEngine(),
        tts_engine=NullTTSEngine(),
    )

    partial_res = orchestrator.process_text("Executar rotina tolerante")
    assert exec_trace == ["fail:passo1", "after:passo2"]
    assert partial_res.state == AssistantState.IDLE
    assert partial_res.status == "execution_error"
    assert partial_res.actions_executed == ["run_routine", "after_fail_step"]
    assert "Falha em passo1." in partial_res.message
    assert "Concluiu passo2." in partial_res.message
    assert partial_res.error_message is not None and "Falha em passo1" in partial_res.error_message

    hist = history_repo.get_by_id(partial_res.history_id)
    assert hist is not None and hist.status == "execution_error"

    cycle_orch_res = orchestrator.process_text("Rodar Ciclo A")
    assert cycle_orch_res.state == AssistantState.IDLE
    assert cycle_orch_res.status == "execution_error"
    assert cycle_orch_res.error_message == "routine_cycle"

