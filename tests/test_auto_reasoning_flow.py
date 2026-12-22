import json

import httpx
import pytest

from panda.__main__ import build_orchestrator
from panda.ai.ollama_client import OllamaInterpreter
from panda.ai.base import InterpretationContext
from panda.config import PandaConfig


def test_history_and_single_execution(tmp_path):
    seen = []

    def reply(request):
        seen.append(json.loads(request.content))
        if len(seen) == 1:
            message = {"content": "", "tool_calls": [
                {"function": {"name": "get_datetime", "arguments": {"bad": 1}}}]}
        else:
            message = {"content": "", "tool_calls": [
                {"function": {"name": "get_datetime", "arguments": {}}}]}
        return httpx.Response(200, json={"message": message, "eval_count": 24, "prompt_eval_count": 600})

    service, db = build_orchestrator(data_dir=tmp_path, silent_mode=True)
    service.interpreter = OllamaInterpreter(transport=httpx.MockTransport(reply))
    try:
        for query, expected in [("Que horas são?", [False, True]),
                                ("Pensa com calma e diga as horas", [True]),
                                ("Que horas são?", [False])]:
            result = service.process_text(query)
            assert result.actions_executed == ["get_datetime"]
            entry = service.history_repo.get_by_id(result.history_id)
            assert [m["think"] for m in entry.reasoning_metrics] == expected
            assert entry.reasoning_metrics[-1]["input_tokens"] == 600
        assert len(seen) == 4
    finally:
        service.interpreter.close()
        db.close()


@pytest.mark.parametrize("text,expected", [
    ("Compare Python e Ruby", [True, True]),
    ("Responde rapidinho, compare A e B", [False, False]),
    ("Olá", [False, True]),
])
def test_invalid_output_bounded(text, expected):
    seen = []

    def respond(req):
        seen.append(json.loads(req.content)["think"])
        return httpx.Response(200, json={"message": {"content": ""}})

    client = OllamaInterpreter(transport=httpx.MockTransport(respond))
    assert client.interpret(InterpretationContext(user_text=text), []).code == "empty_response"
    assert seen == expected


def test_specialist_only_on_demand_and_unsupported_thinking():
    seen = []

    def reply(req):
        payload = json.loads(req.content)
        seen.append((payload["model"], payload["think"]))
        if payload["think"]:
            return httpx.Response(400, json={"error": "model does not support thinking"})
        return httpx.Response(200, json={"message": {"content": "ok"}})

    client = OllamaInterpreter(transport=httpx.MockTransport(reply))
    client.configure_tasks(PandaConfig(ollama_task_models={"complex_chat": "local:12b"}))
    for query in ("Pense com calma e compare A e B", "Oi"):
        assert client.interpret(InterpretationContext(user_text=query), []).message == "ok"
    assert seen == [("local:12b", True), ("local:12b", False), ("gemma4:e4b", False)]


def test_cut_off_tool_call_never_reaches_execution():
    def reply(req):
        return httpx.Response(200, json={"done_reason": "length", "message": {
            "tool_calls": [{"function": {"name": "open_app", "arguments": {"app_name": "Ruby"}}}]
        }})

    client = OllamaInterpreter(transport=httpx.MockTransport(reply))
    result = client.interpret(InterpretationContext(user_text="Abra o Ruby"), [])
    assert result.code == "incomplete_response"


def test_streaming_metrics_and_no_thinking_in_output(monkeypatch):
    from panda import writing
    from panda.ai.reasoning_metrics import get_metrics, reset_metrics

    def answer(req):
        assert json.loads(req.content)["think"]
        return httpx.Response(200, text=json.dumps({"message": {"thinking": "privado", "content": ""}})
                              + "\n" + json.dumps({"message": {"content": "texto"}, "done": True,
                                                  "eval_count": 42, "prompt_eval_count": 35}))

    client = httpx.Client(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(httpx, "Client", lambda **kw: client)
    chunks = []
    reset_metrics()
    try:
        writing.generate(OllamaInterpreter(), writing.WritingRequest("Compare duas versões"),
                         on_chunk=chunks.append, cancelled=lambda: False)
        assert chunks == ["texto"]
        assert get_metrics()[0]["output_tokens"] == 42
        assert "privado" not in str(get_metrics())
    finally:
        reset_metrics()
