"""Check routing against the same action schemas sent to Ollama."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from panda.actions.registration import register_all_actions
from panda.ai.base import DirectReply, ExecuteActions, InterpretationContext
from panda.ai.prompts import build_system_prompt
from panda.ai.tool_catalog import select_tools
from panda.ai.tool_catalog_runtime import interpret_dynamic
from panda.registry.schema import ToolCall


@pytest.fixture
def tools(registry, action_deps):
    # Registration only needs service handles. Avoid opening real desktop backends.
    action_deps.window_manager = object()
    action_deps.audio_backend = object()
    action_deps.spotify_service = object()
    action_deps.local_music_service = object()
    register_all_actions(registry, action_deps)
    return registry.export_ollama_tools()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Toca Nirvana", {"play_music"}),
        ("Toque Queen e abra o Chrome", {"play_music", "open_app"}),
        ("Abre o Discord", {"open_app"}),
        ("Quanto tenho de RAM?", {"inspect_system"}),
        ("Tira um print da tela", {"take_screenshot"}),
        ("Que horas são?", {"get_datetime"}),
        ("PESQUISA PREVISÃO DO TEMPO", {"search_web"}),
        ("Abre o Chrome e toca uma música", {"open_app", "play_music"}),
        ("Coloca o volume do Discord em 50%", {"set_app_volume"}),
    ],
)
def test_select_relevant_tools(text, expected, tools):
    original = deepcopy(tools)
    selected = select_tools(text, tools)
    names = {tool["function"]["name"] for tool in selected}
    assert expected <= names
    assert len(names) == len(selected) < len(tools)
    assert all(tool in original for tool in selected)
    assert tools == original


def test_ambiguous_command_preserves_catalog(tools):
    assert 0 < len(select_tools("Faz aquilo de novo", tools)) <= 18


@pytest.mark.parametrize("text", ["Quanto tenho de RAM?", "Faz aquilo de novo"])
def test_routing_never_restores_filtered_actions(text, tools, registry):
    allowed = [
        tool for tool in tools
        if registry.get(tool["function"]["name"]).category != "inspection"
    ]
    assert len(allowed) < len(tools)
    assert all(tool in allowed for tool in select_tools(text, allowed))
    assert select_tools(text, []) == []


@pytest.mark.parametrize("signal", [
    DirectReply(message="FULL_CATALOG"),
    ExecuteActions(calls=[ToolCall(name="open_app")]),
])
def test_can_expand_once_before_execution(tools, signal):
    ai = Mock()
    ctx = InterpretationContext(user_text="Toca Nirvana")
    final = ExecuteActions(calls=[ToolCall(name="play_music", arguments={"query": "Nirvana"})])
    ai.interpret.side_effect = [signal, final]
    assert interpret_dynamic(ai, ctx, tools) == final
    first, second = ai.interpret.call_args_list
    assert first.args[0].limited_catalog and len(first.args[1]) < len(tools)
    assert len(first.args[1]) < len(second.args[1]) <= 28
    assert all(t in tools for t in second.args[1])
    assert not ctx.limited_catalog


def test_expansion_never_bypasses_permissions(tools):
    ai = Mock()
    allowed = [t for t in tools if t["function"]["name"] != "take_screenshot"]
    ai.interpret.return_value = ExecuteActions(calls=[ToolCall(name="take_screenshot")])
    result = interpret_dynamic(ai, InterpretationContext(user_text="Que horas são?"), allowed)
    assert result.code == "unavailable_tool"
    assert ai.interpret.call_count == 2
    assert all(t in allowed for t in ai.interpret.call_args.args[1])


def test_greeting_does_not_enable_actions(tools):
    ai = Mock()
    ai.interpret.return_value = ExecuteActions(calls=[ToolCall(name="open_app")])
    ctx = InterpretationContext(user_text="Oi!")
    assert interpret_dynamic(ai, ctx, tools).kind == "error"
    assert ai.interpret.call_args.args[1] == []
    assert ai.interpret.call_args.args[0].limited_catalog == frozenset()


def test_no_retry_after_cancel(tools):
    ai = Mock()
    ai.interpret.return_value = DirectReply(message="FULL_CATALOG")
    ctx = InterpretationContext(user_text="Que horas são?")
    assert interpret_dynamic(ai, ctx, tools, lambda: True).code == "cancelled"
    assert ai.interpret.call_count == 1


def test_clarification_keeps_context_and_tools(tools):
    ai = Mock()
    ctx = InterpretationContext(user_text="Spotify", clarification_history=["Qual app?"])
    interpret_dynamic(ai, ctx, tools)
    assert ai.interpret.call_count == 1
    assert ai.interpret.call_args.args[0].clarification_history == ctx.clarification_history
    assert 0 < len(ai.interpret.call_args.args[1]) <= 18


def test_custom_routine_trigger_and_filtered_prompt(tools):
    ai = Mock()
    ctx = InterpretationContext(user_text="Bom dia", available_routines=["Trabalho (gatilhos: bom dia)"])
    interpret_dynamic(ai, ctx, tools)
    request, selected = ai.interpret.call_args.args
    assert [t["function"]["name"] for t in selected] == ["run_routine"]
    prompt = build_system_prompt(request)
    assert "Trabalho" in prompt and "FULL_CATALOG" in prompt
    assert "play_music" not in prompt
