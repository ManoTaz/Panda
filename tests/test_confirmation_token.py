"""A stale confirmation must not hide the current prompt."""

import pytest

from panda.audio.capture import BufferCapture
from panda.core.orchestrator import AssistantState, PandaOrchestrator
from panda.registry.schema import SafetyLevel
from panda.stt.faster_whisper_stt import MockSTTEngine
from panda.tts.base import NullTTSEngine


@pytest.mark.parametrize("approved", [True, False])
def test_stale_token_preserves_active_confirmation(
    panda_config, db_manager, settings_repo, apps_repo, sites_repo,
    routines_repo, history_repo, registry, confirmation_gate, approved,
):
    orchestrator = PandaOrchestrator(
        panda_config, db_manager, settings_repo, apps_repo, sites_repo,
        routines_repo, history_repo, registry, confirmation_gate,
        audio_capture=BufferCapture(), stt_engine=MockSTTEngine(), tts_engine=NullTTSEngine(),
    )
    active = confirmation_gate.create(
        action_name="example", arguments={}, prompt="Confirma a ação atual?",
        safety_level=SafetyLevel.DESTRUCTIVE,
    )
    result = orchestrator.confirm_pending("stale", approved=approved, speak=False)
    assert confirmation_gate.get_active() is active
    assert result.state == orchestrator.state == AssistantState.AWAITING_CONFIRMATION
    assert result.status == "awaiting_confirmation"
    assert result.confirmation_prompt == active.prompt
    assert result.confirmation_token == active.token
    assert orchestrator.confirm_pending(active.token, approved=False, speak=False).status == "cancelled"
    assert confirmation_gate.get_active() is None
    assert orchestrator.state == AssistantState.IDLE
