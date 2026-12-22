"""Ollama HTTP `/api/chat` client implementing CommandInterpreter."""

from __future__ import annotations

import json
import logging
import re
from threading import Lock
from typing import Any

import httpx
from pydantic import ValidationError

from panda.ai.reasoning import ReasoningDecision, decide
from panda.ai.reasoning_runtime import current_turn, measure
from panda.registry.schema import ActionValidationError
from panda.ai.base import (
    AIInterpretation,
    ClarificationRequired,
    CommandInterpreter,
    DirectReply,
    ExecuteActions,
    InterpretationContext,
    InterpretationError,
    ToolCall,
)
from panda.ai.prompts import ACTION_LABEL, build_chat_messages, build_inspection_messages

logger = logging.getLogger("panda.ai.ollama")

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def _extract_json_candidate(text: str) -> tuple[str | None, bool]:
    """Extract a JSON object candidate from model text and indicate if JSON was intended."""
    stripped = text.strip()
    if not stripped:
        return None, False

    fence_match = _JSON_FENCE_RE.search(stripped)
    if fence_match:
        return fence_match.group(1).strip(), True

    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped, True

    if stripped.startswith("{") or "```json" in stripped.lower():
        return stripped, True

    # Check if a structured JSON object with known control keys is embedded
    first_brace = stripped.find("{")
    last_brace = stripped.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidate = stripped[first_brace : last_brace + 1]
        if any(k in candidate for k in ('"tool_calls"', '"kind"', '"clarification"', '"missing_slots"')):
            return candidate, True

    return None, False


def _parse_tool_call_item(raw_item: Any, index: int) -> ToolCall:
    """Parse either an Ollama native tool_call dict or a flat {name, arguments} dict."""
    if not isinstance(raw_item, dict):
        raise ValueError(f"Tool call #{index} inválido: esperado objeto JSON.")

    call_id = str(raw_item.get("id") or "")
    if "function" in raw_item and isinstance(raw_item["function"], dict):
        fn = raw_item["function"]
        name = fn.get("name")
        raw_args = fn.get("arguments", {})
    else:
        name = raw_item.get("name")
        raw_args = raw_item.get("arguments", {})

    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"Tool call #{index} sem nome de função válido.")

    if isinstance(raw_args, str):
        raw_args = raw_args.strip()
        if not raw_args:
            parsed_args: dict[str, Any] = {}
        else:
            decoded = json.loads(raw_args)
            if not isinstance(decoded, dict):
                raise ValueError(f"Argumentos da função '{name}' devem ser um objeto JSON.")
            parsed_args = decoded
    elif raw_args is None:
        parsed_args = {}
    elif isinstance(raw_args, dict):
        parsed_args = raw_args
    else:
        raise ValueError(f"Argumentos inválidos para função '{name}'.")

    return ToolCall(id=call_id, name=name.strip(), arguments=parsed_args)


class OllamaInterpreter(CommandInterpreter):
    """Local LLM interpreter backed by Ollama `/api/chat` over HTTP."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "gemma4:e4b",
        timeout_s: float = 30.0,
        num_ctx: int = 16384,
        keep_alive: str = "30s",
        num_gpu: int = -1,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self.num_ctx = max(2048, int(num_ctx))
        self.keep_alive = str(keep_alive or "30s").strip()
        self.num_gpu = int(num_gpu)
        self._client = client
        self._owns_client = client is None
        self._client_lock = Lock()
        self._closed = False
        self._transport = transport
        self.task_models = {}
        self.thinking = {}
        self.used_models = set()

    def configure_tasks(self, config):
        self.task_models = dict(config.ollama_task_models)
        self.thinking = dict(config.ollama_thinking)

    def model_for(self, task: str) -> str:
        model = self.task_models.get(task, "").strip() or self.model
        if model != self.model and ("cloud" in model.casefold() or not self.is_local()):
            raise ValueError("Os modelos especializados exigem Ollama local.")
        self.used_models.add(model)
        return model

    def thinking_for(self, task: str) -> bool:
        return self.decision(task).think

    def decision(self, task: str, text: str = "") -> ReasoningDecision:
        turn = current_turn.get()
        request = turn.request if turn and turn.request else text
        return decide(request, task, self.thinking.get(task, "auto"))

    def _serialized_keep_alive(self) -> int | str:
        raw = str(self.keep_alive or "30s").strip()
        if raw in {"0", "0s"}:
            return 0
        return raw

    def _build_options(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        opts: dict[str, Any] = dict(extra or {})
        opts["num_ctx"] = self.num_ctx
        if self.num_gpu >= 0:
            opts["num_gpu"] = self.num_gpu
        return opts

    def _post_chat(self, url: Any, payload: dict[str, Any], *, task: str, reason: str, use_timeout: bool = True) -> httpx.Response:
        client = self._get_client()
        kwargs: dict[str, Any] = {"json": payload, "follow_redirects": False}
        if use_timeout and self._owns_client:
            kwargs["timeout"] = self.timeout_s

        def post():
            with measure(task, kwargs["json"], reason) as counts:
                response = client.post(url, **kwargs)
                try:
                    data = response.json()
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    counts.update(data)
                return response

        response = post()
        if (response.status_code == 400 and "num_gpu" in payload.get("options", {})
                and re.search(r"num_gpu", response.text, re.I)
                and re.search(r"unsupported|not supported|unknown|unrecognized", response.text, re.I)):
            logger.warning(
                "Ollama retornou HTTP 400 com num_gpu=%s (%s); repetindo sem num_gpu.",
                payload["options"].get("num_gpu"),
                response.text[:160],
            )
            retry_payload = dict(payload)
            retry_opts = dict(payload["options"])
            retry_opts.pop("num_gpu", None)
            retry_payload["options"] = retry_opts
            kwargs["json"] = retry_payload
            response = post()
        if (response.status_code == 400 and payload.get("think")
                and re.search(r"does not support thinking|thinking is not supported", response.text, re.I)):
            kwargs["json"] = {**kwargs["json"], "think": False}
            reason = "modelo sem suporte a raciocínio"
            response = post()
        return response

    @staticmethod
    def _http_error_detail(response: httpx.Response) -> str:
        try:
            body = response.json()
            if isinstance(body, dict) and body.get("error"):
                return str(body["error"])[:160]
        except Exception:
            pass
        return (response.text or "").strip()[:160]

    def _get_client(self) -> httpx.Client:
        with self._client_lock:
            if self._closed:
                raise RuntimeError("Interpretador Ollama encerrado.")
            if self._client is None:
                self._client = httpx.Client(
                    timeout=self.timeout_s, transport=self._transport,
                    trust_env=httpx.URL(self.base_url).host not in {"127.0.0.1", "::1", "localhost"},
                )
            return self._client

    def close(self) -> None:
        """Release the owned client after all requests finish. Injected clients stay open."""
        with self._client_lock:
            if self._closed:
                return
            self._closed = True
            if self._owns_client and self._client is not None:
                self._client.close()

    def is_local(self) -> bool:
        try:
            url = httpx.URL(self.base_url)
            return (url.scheme in {"http", "https"} and not url.userinfo
                    and url.host in {"localhost", "127.0.0.1", "::1"}
                    and "cloud" not in self.model.casefold())
        except (httpx.InvalidURL, ValueError):
            return False

    def unload_model(self) -> bool:
        """Descarrega imediatamente o modelo da GPU enviando `keep_alive: 0`."""
        try:
            ok = True
            for model in self.used_models.copy() | {self.model}:
                response = self._get_client().post(
                    f"{self.base_url}/api/chat", json={"model": model, "messages": [], "keep_alive": 0},
                    timeout=5.0)
                if response.status_code < 400:
                    self.used_models.discard(model)
                else:
                    ok = False
            return ok
        except Exception:
            return False

    def plan_ui(self, prompt: str) -> str:
        if not self.is_local():
            raise PermissionError("Planejamento visual requer Ollama local.")
        decision = self.decision("plan")
        payload = {
            "model": self.model_for("plan"),
            "format": "json",
            "stream": False,
            "think": decision.think,
            "keep_alive": self._serialized_keep_alive(),
            "messages": [{"role": "user", "content": prompt}],
            "options": self._build_options({"temperature": 0, "num_predict": 3000 if decision.think else 900}),
        }
        response = self._post_chat(f"{self.base_url}/api/chat", payload, task="plan", reason=decision.reason)
        response.raise_for_status()
        return response.json()["message"]["content"]

    def summarize_inspection(self, ctx: InterpretationContext, results: list[dict]) -> str | None:
        """Return display-only text. On failure the caller keeps the original report."""
        if not results or not self.is_local():
            return None
        try:
            url = httpx.URL(f"{self.base_url}/api/chat")
            payload = {
                "model": self.model,
                "messages": build_inspection_messages(ctx, results),
                "stream": False,
                "think": False,
                "keep_alive": self._serialized_keep_alive(),
                "options": self._build_options({"temperature": 0, "num_predict": 256}),
            }
            response = self._post_chat(url, payload, task="chat", reason="resumo de inspeção")
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or data.get("error") or data.get("done_reason") == "length":
                return None
            message = data.get("message")
            if not isinstance(message, dict) or message.get("tool_calls"):
                return None
            content = message.get("content")
            if not isinstance(content, str):
                return None
            text = content.strip()
            if (not text or len(text) > 1000 or text.startswith(("[", "<", "```"))
                    or _extract_json_candidate(text)[1]):
                return None
            return text
        except (httpx.HTTPError, httpx.InvalidURL, RuntimeError, ValueError, TypeError):
            return None

    def interpret(
        self,
        ctx: InterpretationContext,
        tools: list[dict[str, Any]],
    ) -> AIInterpretation:
        turn = current_turn.get()
        decision = self.decision("chat", ctx.user_text)
        correction = False
        for attempt in range(2):
            messages = build_chat_messages(ctx)
            # Approximate prompt budget. Keep the request, observations and tool schemas intact.
            budget = (self.num_ctx - 384) * 3 - len(json.dumps(tools, ensure_ascii=False))
            while len(messages) > 2 and sum(len(m["content"]) for m in messages) > budget:
                messages.pop(1)
                if messages[1]["role"] == "assistant":
                    messages.pop(1)
            if sum(len(m["content"]) for m in messages) > budget and ctx.memories:
                ctx = ctx.model_copy(update={"memories": [], "recent_turns": []})
                messages = build_chat_messages(ctx)
            if correction:
                messages[0]["content"] += (
                    "\nO pedido atual requer uma nova chamada de ferramenta, mesmo se repetido. "
                    "Se faltar um argumento obrigatório, use a resposta estruturada de esclarecimento."
                )
            if turn and turn.cancelled():
                return InterpretationError(code="cancelled", message="Pedido cancelado.")
            if attempt:
                messages[0]["content"] += " Responda no formato solicitado, respeitando os parâmetros das ferramentas."
            result = self._interpret_once(messages, tools, decision)
            if turn and isinstance(result, ExecuteActions):
                shown = {t["function"]["name"] for t in tools}
                try:
                    for call in result.calls:
                        if call.name in shown:
                            turn.validate(call.name, call.arguments)
                except ActionValidationError:
                    if attempt or turn.retried:
                        return result  # Normal validation will reject it.
                    result = InterpretationError(code="invalid_tool_calls",
                                                 message="Parâmetros da ação inválidos.")
            missing_music_call = (
                not ctx.tool_observations
                and any(t["function"]["name"] == "play_music" for t in tools)
                and re.fullmatch(r"(?:panda[, ]+)?(?:toca|toque|tocar) [^?!;]+[.!]?", ctx.user_text.strip(), re.I)
            )
            if isinstance(result, DirectReply) and (ACTION_LABEL.search(result.message) or missing_music_call):
                if attempt or not tools or (turn and turn.retried):
                    return InterpretationError(code="invalid_action_text",
                                               message="Não executei essa ação. Pode repetir o pedido?")
            elif isinstance(result, InterpretationError) and result.code == "context_length":
                if attempt or (turn and turn.retried) or not (ctx.recent_turns or ctx.memories):
                    return result
                if turn:
                    turn.retried = True
                ctx = ctx.model_copy(update={"recent_turns": [], "memories": []})
                continue
            elif isinstance(result, InterpretationError) and result.code in {
                "invalid_structured_json", "invalid_structured_payload", "empty_response",
                "empty_tool_calls", "invalid_tool_calls", "unrecognized_structured_json",
                "invalid_clarification_payload", "incomplete_response", "missing_message",
            }:
                if attempt or (turn and turn.retried):
                    return result
            else:
                return result
            if turn:
                turn.retried = True
            escalate = not decision.manual and self.thinking.get("chat", "auto") == "auto"
            decision = ReasoningDecision(decision.think or escalate, decision.score,
                                         "nova tentativa após resposta inválida", decision.manual)
            correction = isinstance(result, DirectReply)
            if correction:
                ctx = ctx.model_copy(update={"recent_turns": []})
        return result

    def _interpret_once(self, messages, tools, decision) -> AIInterpretation:
        payload: dict[str, Any] = {
            "model": self.model_for("complex_chat") if decision.think and decision.score >= 5 else self.model,
            "think": decision.think,
            "messages": messages,
            "tools": tools,
            "stream": False,
            "keep_alive": self._serialized_keep_alive(),
            "options": self._build_options({"temperature": 0.1}),
        }
        url = f"{self.base_url}/api/chat"

        try:
            response = self._post_chat(url, payload, task="chat", reason=decision.reason, use_timeout=self._owns_client)
        except httpx.TimeoutException as exc:
            return InterpretationError(
                code="ollama_timeout",
                message=f"Tempo limite excedido ao consultar Ollama ({self.timeout_s}s): {exc}",
            )
        except httpx.HTTPError as exc:
            return InterpretationError(
                code="ollama_unavailable",
                message=f"Não foi possível conectar ao Ollama em {self.base_url}: {exc}",
            )
        except Exception as exc:
            return InterpretationError(
                code="ollama_unexpected_error",
                message=f"Erro inesperado ao consultar Ollama: {exc}",
            )

        if response.status_code >= 400:
            detail = self._http_error_detail(response)
            if response.status_code == 400 and "context length" in detail.casefold():
                return InterpretationError(code="context_length",
                    message="O pedido excede o contexto do Ollama. Reduza o texto ou aumente o contexto em Voz e IA.")
            msg = (
                f"Ollama retornou erro HTTP {response.status_code}: {detail}"
                if detail
                else f"Ollama retornou erro HTTP {response.status_code}."
            )
            return InterpretationError(
                code="ollama_http_error",
                message=msg,
                raw_output=response.text,
            )

        try:
            data = response.json()
        except Exception as exc:
            return InterpretationError(
                code="invalid_response_json",
                message=f"Resposta do Ollama não é um JSON válido: {exc}",
                raw_output=response.text,
            )

        if not isinstance(data, dict):
            return InterpretationError(
                code="invalid_response_payload",
                message="Resposta do Ollama não é um objeto JSON.",
                raw_output=response.text,
            )

        if "error" in data and data["error"]:
            return InterpretationError(
                code="ollama_api_error",
                message=f"Erro da API Ollama: {data['error']}",
                raw_output=response.text,
            )

        if data.get("done_reason") == "length":
            return InterpretationError(code="incomplete_response",
                                       message="A resposta foi interrompida pelo limite de tokens.")
        message = data.get("message")
        if not isinstance(message, dict):
            return InterpretationError(
                code="missing_message",
                message="Resposta do Ollama sem campo 'message'.",
                raw_output=response.text,
            )

        content = str(message.get("content") or "").strip()
        raw_tool_calls = message.get("tool_calls")

        # 1. Native Ollama tool_calls
        if isinstance(raw_tool_calls, list) and len(raw_tool_calls) > 0:
            try:
                calls = [
                    _parse_tool_call_item(item, idx)
                    for idx, item in enumerate(raw_tool_calls)
                ]
            except (ValueError, json.JSONDecodeError, ValidationError) as exc:
                return InterpretationError(
                    code="invalid_tool_calls",
                    message=f"Falha ao interpretar tool_calls do modelo: {exc}",
                    raw_output=json.dumps(raw_tool_calls, ensure_ascii=False),
                )
            if len(calls) == 1 and calls[0].name == "clarification":
                # Gemma may emit a question as a native call. Suggested names are unverified.
                return self._interpret_structured_dict(
                    {**calls[0].arguments, "kind": "clarification", "options": []}, content
                )
            return ExecuteActions(
                calls=calls,
                assistant_message=None if ACTION_LABEL.search(content) else content or None,
            )

        # 2. Structured JSON fallback inside message.content
        json_candidate, intended_json = _extract_json_candidate(content)
        if intended_json and json_candidate is not None:
            try:
                parsed = json.loads(json_candidate)
            except json.JSONDecodeError as exc:
                return InterpretationError(
                    code="invalid_structured_json",
                    message=f"JSON estruturado retornado pelo modelo é inválido: {exc}",
                    raw_output=content,
                )

            if not isinstance(parsed, dict):
                return InterpretationError(
                    code="invalid_structured_payload",
                    message="JSON estruturado deve ser um objeto.",
                    raw_output=content,
                )

            return self._interpret_structured_dict(parsed, content)

        # 3. Plain conversational pt-BR text
        if content:
            return DirectReply(message=content)

        return InterpretationError(
            code="empty_response",
            message="O modelo retornou uma mensagem vazia.",
            raw_output=response.text,
        )

    @staticmethod
    def _interpret_structured_dict(parsed: dict[str, Any], raw_content: str) -> AIInterpretation:
        kind = parsed.get("kind")

        if kind == "clarification" or (
            "question" in parsed and ("missing_slots" in parsed or "options" in parsed)
        ):
            try:
                return ClarificationRequired(
                    question=str(parsed["question"]),
                    options=[str(o) for o in (parsed.get("options") or [])],
                    missing_slots=[str(s) for s in (parsed.get("missing_slots") or [])],
                )
            except (KeyError, TypeError, ValidationError) as exc:
                return InterpretationError(
                    code="invalid_clarification_payload",
                    message=f"Payload de esclarecimento inválido: {exc}",
                    raw_output=raw_content,
                )

        if "tool_calls" in parsed or (kind == "execute" and "calls" in parsed):
            raw_calls = parsed.get("tool_calls") if "tool_calls" in parsed else parsed.get("calls")
            if not isinstance(raw_calls, list) or not raw_calls:
                return InterpretationError(
                    code="empty_tool_calls",
                    message="Lista 'tool_calls' vazia ou inválida no JSON estruturado.",
                    raw_output=raw_content,
                )
            try:
                calls = [
                    _parse_tool_call_item(item, idx)
                    for idx, item in enumerate(raw_calls)
                ]
            except (ValueError, json.JSONDecodeError, ValidationError) as exc:
                return InterpretationError(
                    code="invalid_tool_calls",
                    message=f"Falha ao validar tool_calls do JSON estruturado: {exc}",
                    raw_output=raw_content,
                )
            assistant_msg = parsed.get("assistant_message") or parsed.get("message")
            return ExecuteActions(
                calls=calls,
                assistant_message=str(assistant_msg) if assistant_msg else None,
            )

        if "name" in parsed and "arguments" in parsed:
            try:
                call = _parse_tool_call_item(parsed, 0)
            except (ValueError, json.JSONDecodeError, ValidationError) as exc:
                return InterpretationError(
                    code="invalid_tool_calls",
                    message=f"Falha ao validar chamada única no JSON estruturado: {exc}",
                    raw_output=raw_content,
                )
            return ExecuteActions(calls=[call])

        if kind == "reply" and "message" in parsed:
            flag = parsed.get("expects_reply")
            end_flag = parsed.get("end_session")
            raw_emotion = str(parsed.get("emotion") or "neutral").strip().casefold()
            emotion = raw_emotion if raw_emotion in {"neutral", "proud", "curious", "shy", "worried", "excited"} else "neutral"
            return DirectReply(
                message=str(parsed["message"]),
                expects_reply=flag if isinstance(flag, bool) else None,
                end_session=bool(end_flag) if isinstance(end_flag, bool) else False,
                emotion=emotion,  # type: ignore[arg-type]
            )

        if "message" in parsed and len(parsed) == 1:
            return DirectReply(message=str(parsed["message"]))

        return InterpretationError(
            code="unrecognized_structured_json",
            message="Objeto JSON retornado pelo modelo não corresponde a nenhum contrato esperado.",
            raw_output=raw_content,
        )
