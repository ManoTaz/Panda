"""Black-box unit tests for OllamaInterpreter using httpx.MockTransport."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from panda.ai.base import (
    ClarificationRequired,
    ContextTurn,
    DirectReply,
    ExecuteActions,
    InterpretationContext,
    InterpretationError,
)
from panda.ai.ollama_client import OllamaInterpreter


def _make_ctx(
    user_text: str,
    *,
    preferences: dict[str, Any] | None = None,
    recent_turns: list[ContextTurn] | None = None,
    recent_entities: dict[str, Any] | None = None,
) -> InterpretationContext:
    return InterpretationContext(
        user_text=user_text,
        preferences=preferences
        or {
            "default_music_service": "spotify",
            "default_browser": "system",
            "default_search_engine": "google",
            "local_music_dirs": [],
        },
        recent_turns=recent_turns or [],
        recent_entities=recent_entities or {},
        available_apps=["Spotify", "VS Code"],
        available_sites=["GitHub"],
        available_routines=["Modo Trabalho"],
    )


def test_ollama_native_tool_calls_dict_and_stringified_arguments() -> None:
    captured_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "function": {
                                "name": "get_datetime",
                                "arguments": {"include_seconds": True},
                            },
                        },
                        {
                            "id": "call_2",
                            "function": {
                                "name": "play_music",
                                "arguments": '{"query": "Everlong"}',
                            },
                        },
                    ],
                }
            },
        )

    interpreter = OllamaInterpreter(transport=httpx.MockTransport(handler))
    result = interpreter.interpret(_make_ctx("Que horas são e toca Everlong"), tools=[])

    assert isinstance(result, ExecuteActions)
    assert len(result.calls) == 2
    assert result.calls[0].name == "get_datetime"
    assert result.calls[0].arguments == {"include_seconds": True}
    assert result.calls[1].name == "play_music"
    assert result.calls[1].arguments == {"query": "Everlong"}
    assert captured_requests[0]["stream"] is False
    assert captured_requests[0]["options"]["temperature"] == 0.1


def test_ollama_structured_json_fallback_fenced_and_plain() -> None:
    payloads = [
        '```json\n{"tool_calls": [{"name": "get_datetime", "arguments": {"include_seconds": false}}]}\n```',
        '{"tool_calls": [{"name": "get_assistant_info", "arguments": {}}]}',
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        content = payloads.pop(0)
        return httpx.Response(200, json={"message": {"role": "assistant", "content": content}})

    interpreter = OllamaInterpreter(transport=httpx.MockTransport(handler))

    res1 = interpreter.interpret(_make_ctx("Que horas são?"), tools=[])
    assert isinstance(res1, ExecuteActions)
    assert res1.calls[0].name == "get_datetime"
    assert res1.calls[0].arguments == {"include_seconds": False}

    res2 = interpreter.interpret(_make_ctx("Sobre você"), tools=[])
    assert isinstance(res2, ExecuteActions)
    assert res2.calls[0].name == "get_assistant_info"


def test_ollama_clarification_required_and_direct_reply() -> None:
    responses = [
        {
            "message": {
                "role": "assistant",
                "content": json.dumps(
                    {
                        "kind": "clarification",
                        "question": "Você quer reiniciar imediatamente ou agendar um atraso?",
                        "options": ["Agora", "Em 60 segundos"],
                        "missing_slots": ["delay_seconds"],
                    },
                    ensure_ascii=False,
                ),
            }
        },
        {
            "message": {
                "role": "assistant",
                "content": "Olá! Estou pronto para ajudar no que precisar.",
            }
        },
        {
            "message": {
                "role": "assistant",
                "content": '{"kind": "reply", "message": "Tudo certo por aqui!"}',
            }
        },
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=responses.pop(0))

    interpreter = OllamaInterpreter(transport=httpx.MockTransport(handler))

    clar = interpreter.interpret(_make_ctx("Reinicia"), tools=[])
    assert isinstance(clar, ClarificationRequired)
    assert "reiniciar" in clar.question.lower()
    assert clar.options == ["Agora", "Em 60 segundos"]
    assert clar.missing_slots == ["delay_seconds"]

    reply1 = interpreter.interpret(_make_ctx("Oi Panda"), tools=[])
    assert isinstance(reply1, DirectReply)
    assert "pronto para ajudar" in reply1.message

    reply2 = interpreter.interpret(_make_ctx("Tudo bem?"), tools=[])
    assert isinstance(reply2, DirectReply)
    assert reply2.message == "Tudo certo por aqui!"


@pytest.mark.parametrize(
    ("mode", "expected_code"),
    [
        ("http_500", "ollama_http_error"),
        ("timeout", "ollama_timeout"),
        ("connect_error", "ollama_unavailable"),
        ("invalid_http_json", "invalid_response_json"),
        ("invalid_structured_json", "invalid_structured_json"),
        ("empty_content", "empty_response"),
    ],
)
def test_ollama_error_handling_never_raises_unhandled(mode: str, expected_code: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if mode == "http_500":
            return httpx.Response(500, text="Internal Server Error")
        if mode == "timeout":
            raise httpx.ReadTimeout("Timed out", request=request)
        if mode == "connect_error":
            raise httpx.ConnectError("Connection refused", request=request)
        if mode == "invalid_http_json":
            return httpx.Response(200, text="not-json-at-all")
        if mode == "invalid_structured_json":
            return httpx.Response(
                200,
                json={"message": {"role": "assistant", "content": '{"tool_calls": [broken'}},
            )
        return httpx.Response(200, json={"message": {"role": "assistant", "content": ""}})

    interpreter = OllamaInterpreter(transport=httpx.MockTransport(handler))
    result = interpreter.interpret(_make_ctx("Teste"), tools=[])
    assert isinstance(result, InterpretationError)
    assert result.code == expected_code


def test_ollama_preference_injection_and_recent_context_resolution() -> None:
    captured_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "play_music",
                                "arguments": {"query": "Everlong"},
                            }
                        }
                    ],
                }
            },
        )

    ctx = _make_ctx(
        "Coloca Everlong pra tocar aí",
        preferences={
            "default_music_service": "local",
            "default_browser": "edge",
            "default_search_engine": "duckduckgo",
            "local_music_dirs": ["C:\\Musicas"],
        },
        recent_turns=[
            ContextTurn(
                user_text="Abre o Spotify",
                assistant_message="Abrindo Spotify.",
                actions_executed=["open_app"],
                entities={"last_app": "spotify"},
            )
        ],
        recent_entities={"last_app": "spotify"},
    )

    interpreter = OllamaInterpreter(transport=httpx.MockTransport(handler))
    result = interpreter.interpret(ctx, tools=[])

    assert isinstance(result, ExecuteActions)
    assert result.calls[0].name == "play_music"
    assert result.calls[0].arguments == {"query": "Everlong"}

    messages = captured_payloads[0]["messages"]
    system_prompt = messages[0]["content"]
    assert "default_music_service): local" in system_prompt
    assert "default_browser): edge" in system_prompt
    assert "default_search_engine): duckduckgo" in system_prompt
    assert '"last_app": "spotify"' in system_prompt
    assert any(m["role"] == "user" and m["content"] == "Abre o Spotify" for m in messages)
    assert messages[-1] == {"role": "user", "content": "Coloca Everlong pra tocar aí"}
