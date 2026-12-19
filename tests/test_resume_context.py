from panda.registry.schema import ActionResult, SafetyLevel
from test_pipeline_e2e import _EmptyArgs, _make_orchestrator


def test_turn_preserves_only_current_queue_entities_across_confirmations(action_deps):
    deps = action_deps
    steps = [
        ("select_app", SafetyLevel.SAFE, {"last_app": "player", "volume": 20}),
        ("adjust", SafetyLevel.DESTRUCTIVE, {"volume": 30}),
        ("finish", SafetyLevel.DESTRUCTIVE, {"finished": True}),
    ]
    calls = []
    for name, level, updates in steps:
        deps.registry.register(
            name=name, description=name, args_model=_EmptyArgs,
            safety_level=level, category="test",
            handler=lambda args, data=updates: ActionResult(
                success=True, message="ok", context_updates=data
            ),
        )
        calls.append({"function": {"name": name, "arguments": {}}})

    orchestrator, _ = _make_orchestrator(
        panda_config=deps.config, db_manager=deps.db,
        settings_repo=deps.settings_repo, apps_repo=deps.apps_repo,
        sites_repo=deps.sites_repo, routines_repo=deps.routines_repo,
        history_repo=deps.history_repo, registry=deps.registry,
        confirmation_gate=deps.confirmation_gate,
        ollama_responses=[{"message": {"role": "assistant", "content": "", "tool_calls": calls}}],
    )
    orchestrator.context_window.update_entities({"previous": 1})
    result = orchestrator.process_text("Execute os passos", speak=False)
    for _ in range(2):
        assert result.status == "awaiting_confirmation"
        result = orchestrator.confirm_pending(result.confirmation_token, approved=True, speak=False)
    assert result.status == "success"
    turn, = orchestrator.context_window.get_recent_turns()
    assert turn.entities == {"last_app": "player", "volume": 30, "finished": True}
