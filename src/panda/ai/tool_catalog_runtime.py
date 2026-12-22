"""Route only within the caller's permitted catalog, before execution."""

from collections.abc import Callable
from typing import Any

from panda.ai.base import (
    AIInterpretation, CommandInterpreter, DirectReply, ExecuteActions,
    InterpretationContext, InterpretationError,
)
from panda.ai.tool_catalog import select_tools


def interpret_dynamic(
    interpreter: CommandInterpreter,
    ctx: InterpretationContext,
    tools: list[dict[str, Any]],
    cancelled: Callable[[], bool] | None = None,
) -> AIInterpretation:
    # A clarification can refer to another domain from an earlier turn.
    selected = select_tools(" ".join([*ctx.clarification_history, ctx.user_text]), tools)
    # A custom trigger can overlap any domain, even a greeting like "bom dia".
    if ctx.available_routines and len(selected) < len(tools):
        selected = [t for t in tools if t in selected or t["function"]["name"] == "run_routine"]
    narrowed = len(selected) < len(tools)
    shown = frozenset(t["function"]["name"] for t in selected)
    others = tuple(t["function"]["name"] for t in tools if t["function"]["name"] not in shown)
    request = ctx.model_copy(update={"limited_catalog": shown, "other_tools": others if len(shown) > 1 else ()}) if narrowed else ctx
    result = interpreter.interpret(request, selected)
    if narrowed and selected:
        missing = isinstance(result, ExecuteActions) and any(c.name not in shown for c in result.calls)
        expand = isinstance(result, DirectReply) and result.message.strip().startswith("FULL_CATALOG")
        if missing or expand:
            if cancelled and cancelled():
                return InterpretationError(code="cancelled", message="Pedido cancelado.")
            requested = {c.name for c in result.calls} if missing else set()
            if expand:
                requested = set(result.message.replace(":", " ").replace(",", " ").split()) & set(others)
            priority = shown | requested | {name for turn in ctx.recent_turns[-2:]
                                           for name in turn.actions_executed}
            expanded = sorted(tools, key=lambda t: t["function"]["name"] not in priority)[:28]
            shown = frozenset(t["function"]["name"] for t in expanded)
            result = interpreter.interpret(ctx.model_copy(update={"limited_catalog": shown}), expanded)
    if isinstance(result, DirectReply) and result.message.strip().startswith("FULL_CATALOG"):
        return InterpretationError(code="unclear_request", message="Pode explicar o que deseja fazer?")

    if isinstance(result, ExecuteActions):
        allowed = shown
        if not selected or any(c.name not in allowed for c in result.calls):
            return InterpretationError(code="unavailable_tool", message="Ação indisponível neste modo.")
    return result
