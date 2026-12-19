from unittest.mock import Mock

from pydantic import BaseModel

from panda.ai.base import ExecuteActions
from panda.core.orchestrator import AssistantState, PandaOrchestrator
from panda.registry.schema import SafetyLevel, ToolCall
from panda.registry.security import ConfirmationGate


class EmptyArgs(BaseModel):
    pass


def test_cancel_after_expiry(panda_config, db_manager, settings_repo, apps_repo,
                             sites_repo, routines_repo, history_repo, registry):
    now = 0.0
    gate = ConfirmationGate(ttl_seconds=10, clock=lambda: now)
    handler = Mock()
    registry.register(name="test_action", description="Teste", args_model=EmptyArgs,
                      handler=handler, safety_level=SafetyLevel.DESTRUCTIVE)
    interpreter = Mock()
    interpreter.interpret.return_value = ExecuteActions(
        calls=[ToolCall(name="test_action", arguments={})]
    )
    assistant = PandaOrchestrator(
        panda_config, db_manager, settings_repo, apps_repo, sites_repo,
        routines_repo, history_repo, registry, gate,
        interpreter=interpreter, silent_mode=True,
    )
    pending = assistant.process_text("Teste")
    assert pending.state == AssistantState.AWAITING_CONFIRMATION
    now += gate.ttl_seconds + 1
    assistant.cancel_pending()

    record = history_repo.get_by_id(pending.history_id)
    assert record.status == "cancelled"
    assert record.confirmation_state == "expired"
    assert pending.confirmation_token not in assistant._pending_exec_meta
    assert assistant.state == AssistantState.IDLE
    handler.assert_not_called()
