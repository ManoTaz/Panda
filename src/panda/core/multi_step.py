"""Encadeamento multi-passo curto para ferramentas somente leitura.

Complementa o `DynamicTaskPlanner` / `ui_workflow.py` (que cuidam de autonomia de UI)
sem adicionar overhead em comandos simples de 1 passo.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from panda.ai.base import (
    AIInterpretation,
    DirectReply,
    ExecuteActions,
    InterpretationContext,
)
from panda.registry.autonomy import (
    HARD_BLOCKED_ACTIONS,
    detect_prompt_injection,
    wrap_untrusted_content,
)
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionNotFoundError, ActionValidationError, SafetyLevel

logger = logging.getLogger("panda.core.multi_step")

MAX_OBSERVATION_CHARS = 2500

READ_ONLY_CHAINABLE_TOOLS: frozenset[str] = frozenset(
    {
        "recall_memories",
        "read_document",
        "search_in_document",
        "compare_documents",
        "search_knowledge_base",
        "lookup_web",
        "list_open_windows",
        "list_reminders",
        "focus_status",
        "get_datetime",
        "list_apps",
    }
) - HARD_BLOCKED_ACTIONS


def _canonical_args_key(action_name: str, arguments: dict[str, Any]) -> tuple[str, str]:
    try:
        args_json = json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        args_json = str(arguments or {})
    return (action_name.strip().casefold(), args_json)


def format_tool_observation(action_name: str, raw_text: str) -> str:
    """Trunca, verifica sinais de prompt injection e envolve em `<untrusted_data>`."""
    text = str(raw_text or "").strip()
    if len(text) > MAX_OBSERVATION_CHARS:
        text = text[:MAX_OBSERVATION_CHARS].rstrip() + "..."
    hits = detect_prompt_injection(text)
    if hits:
        logger.warning(
            "Possível prompt injection detectado no retorno de '%s': %s",
            action_name,
            ", ".join(hits),
        )
    return wrap_untrusted_content(
        f"tool:{action_name}",
        text,
        max_chars=MAX_OBSERVATION_CHARS,
    )


def _execute_read_only_step(
    registry: FunctionRegistry,
    action_name: str,
    arguments: dict[str, Any],
    *,
    lookup_web_fn: Callable[[str], str] | None = None,
) -> tuple[bool, str]:
    """Executa uma única ferramenta segura de leitura e retorna `(executou, texto)`."""
    try:
        spec, validated = registry.validate_call(action_name, arguments)
    except (ActionNotFoundError, ActionValidationError):
        return False, ""

    if spec.requires_confirmation or spec.safety_level != SafetyLevel.SAFE:
        return False, ""

    if action_name == "lookup_web":
        if lookup_web_fn is None:
            return False, ""
        query = str(getattr(validated, "query", "") or "").strip()
        if not query:
            return False, ""
        try:
            return True, str(lookup_web_fn(query) or "")
        except Exception as exc:
            return True, f"Falha na consulta web: {exc}"

    try:
        res = spec.handler(validated)
    except Exception as exc:
        return True, f"Erro ao consultar {action_name}: {exc}"

    payload = res.message
    if res.data:
        try:
            data_str = json.dumps(res.data, ensure_ascii=False, default=str)
            if len(data_str) <= MAX_OBSERVATION_CHARS:
                payload = f"{res.message}\nDados: {data_str}" if res.message else data_str
        except Exception:
            pass
    return True, payload


def run_multi_step_interpretation(
    interpret_fn: Callable[[InterpretationContext, list[dict[str, Any]]], AIInterpretation],
    ctx: InterpretationContext,
    tools: list[dict[str, Any]],
    registry: FunctionRegistry,
    *,
    max_steps: int = 4,
    cancelled: Callable[[], bool] | None = None,
    lookup_web_fn: Callable[[str], str] | None = None,
) -> AIInterpretation:
    """Executa até `max_steps` turnos quando o modelo encadeia leituras seguras.

    Comandos simples de 1 passo (DirectReply, ClarificationRequired ou qualquer ação
    fora de `READ_ONLY_CHAINABLE_TOOLS`) saem imediatamente após a 1ª chamada.
    """
    is_cancelled = cancelled or (lambda: False)
    step_limit = max(1, min(int(max_steps), 6))
    seen_calls: set[tuple[str, str]] = set()
    observations: list[str] = list(ctx.tool_observations)
    last_raw_summary = ""

    current_ctx = ctx
    first_result = interpret_fn(current_ctx, tools)
    result = first_result

    for step_idx in range(step_limit - 1):
        if is_cancelled():
            return result
        if not isinstance(result, ExecuteActions) or len(result.calls) != 1:
            return result

        call = result.calls[0]
        if call.name not in READ_ONLY_CHAINABLE_TOOLS:
            return result
        # Consultas determinísticas diretas (ex.: relógio) no 1º passo não precisam de 2ª inferência.
        if step_idx == 0 and call.name == "get_datetime":
            return result

        # Fronteira de segurança: qualquer ação com confirmação ou não-SAFE sai do loop.
        if call.name not in registry:
            return result
        spec = registry.get(call.name)
        if spec.requires_confirmation or spec.safety_level != SafetyLevel.SAFE:
            return result

        call_key = _canonical_args_key(call.name, call.arguments)
        if call_key in seen_calls:
            logger.info("Loop multi-passo encerrado por chamada duplicada: %s", call.name)
            if step_idx == 1:
                return first_result
            return DirectReply(
                message=last_raw_summary or "Já consultei essas informações e não houve dados novos."
            )
        seen_calls.add(call_key)

        executed, raw_output = _execute_read_only_step(
            registry,
            call.name,
            call.arguments,
            lookup_web_fn=lookup_web_fn,
        )
        if not executed:
            return result

        last_raw_summary = raw_output
        observations.append(format_tool_observation(call.name, raw_output))

        if is_cancelled():
            return DirectReply(message=last_raw_summary) if last_raw_summary else result

        current_ctx = ctx.model_copy(update={"tool_observations": list(observations)})
        next_result = interpret_fn(current_ctx, tools)
        if getattr(next_result, "kind", None) == "error" and step_idx == 0:
            return first_result
        result = next_result

    return result


__all__ = [
    "MAX_OBSERVATION_CHARS",
    "READ_ONLY_CHAINABLE_TOOLS",
    "format_tool_observation",
    "run_multi_step_interpretation",
]
