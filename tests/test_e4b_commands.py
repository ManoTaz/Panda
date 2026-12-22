import json

import httpx

from panda.ai.base import ContextTurn, ExecuteActions, InterpretationContext
from panda.ai.ollama_client import OllamaInterpreter
from panda.config import PandaConfig


def test_repeated_music_label_is_never_executed_as_text():
    seen = []
    label = "[Ações: play_music] Toca Foo Fighters no Spotify."

    def respond(request):
        seen.append(json.loads(request.content))
        if len(seen) == 1:
            return httpx.Response(200, json={"message": {"content": label}})
        call = {"name": "play_music", "arguments": {"query": "Foo Fighters"}}
        return httpx.Response(200, json={"message": {"tool_calls": [{"function": call}]}})

    client = OllamaInterpreter(transport=httpx.MockTransport(respond))
    turn = ContextTurn(user_text="Toca música", assistant_message=label, actions_executed=["play_music"])
    ctx = InterpretationContext(user_text="Toca Foo Fighters.", recent_turns=[turn] * 4)
    result = client.interpret(ctx, [{"function": {"name": "play_music"}}])
    assert isinstance(result, ExecuteActions)
    assert result.calls[0].arguments == {"query": "Foo Fighters"}
    assert len(seen) == 2
    for payload in seen:
        assert payload["model"] == "gemma4:e4b"
        assert payload["options"]["num_ctx"] == 16384
        assert payload["think"] is False
        assert all("[Ações:" not in m["content"] for m in payload["messages"])
        assert payload["messages"][-1]["content"] == ctx.user_text


def test_context_retry_preserves_gpu_and_request():
    seen = []

    def respond(request):
        seen.append(json.loads(request.content))
        return httpx.Response(400, json={"error": "the prompt is longer than the context length"})

    client = OllamaInterpreter(num_gpu=20, transport=httpx.MockTransport(respond))
    ctx = InterpretationContext(user_text="Teste", recent_turns=[
        ContextTurn(user_text="Olá", assistant_message="Oi")])
    assert client.interpret(ctx, []).code == "context_length"
    assert len(seen) == 2
    assert len(seen[1]["messages"]) < len(seen[0]["messages"])
    assert all(p["options"]["num_gpu"] == 20 for p in seen)
    assert seen[1]["messages"][-1]["content"] == "Teste"


def test_task_overrides_are_optional():
    client = OllamaInterpreter()
    client.configure_tasks(PandaConfig(ollama_task_models={"writing": "gemma4:12b"},
                                       ollama_thinking={"writing": True}))
    assert client.model_for("writing") == "gemma4:12b"
    assert client.thinking_for("writing")
    assert client.model_for("vision") == "gemma4:e4b"
    assert not client.thinking_for("chat")
