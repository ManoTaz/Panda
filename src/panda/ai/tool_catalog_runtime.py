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
    selected = tools if ctx.clarification_history else select_tools(ctx.user_text, tools)
    # A custom trigger can overlap any domain, even a greeting like "bom dia".
    if ctx.available_routines and len(selected) < len(tools):
        selected = [t for t in tools if t in selected or t["function"]["name"] == "run_routine"]
    narrowed = len(selected) < len(tools)
    shown = frozenset(t["function"]["name"] for t in selected)
    request = ctx.model_copy(update={"limited_catalog": shown}) if narrowed else ctx
    result = interpreter.interpret(request, selected)
    if narrowed and selected:
        missing = isinstance(result, ExecuteActions) and any(c.name not in shown for c in result.calls)
        expand = isinstance(result, DirectReply) and result.message.strip() == "FULL_CATALOG"
        if missing or expand:
            if cancelled and cancelled():
                return InterpretationError(code="cancelled", message="Pedido cancelado.")
            result = interpreter.interpret(ctx, tools)

    if isinstance(result, ExecuteActions):
        allowed = {t["function"]["name"] for t in tools}
        if not selected or any(c.name not in allowed for c in result.calls):
            return InterpretationError(code="unavailable_tool", message="Ação indisponível neste modo.")
    return result
