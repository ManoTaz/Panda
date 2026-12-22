"""Per-turn Ollama counters. Do not store prompts, generated content or thinking."""

from contextvars import ContextVar
from typing import Any


_calls: ContextVar[list[dict[str, Any]] | None] = ContextVar("panda_calls", default=None)


def reset_metrics() -> None:
    """Start a new collection before dispatching a turn or copying its context."""
    _calls.set([])


def record_metric(*, model: str, task: str, reason: str, think: bool, elapsed_ms: float,
                  input_tokens: int | None, output_tokens: int | None) -> None:
    """Record only counters and static routing labels within an active turn."""
    calls = _calls.get()
    if calls is None:
        return
    calls.append({
        "model": model, "task": task, "reason": reason, "think": think,
        "elapsed_ms": round(elapsed_ms), "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    })


def get_metrics() -> list[dict[str, Any]]:
    """Return a snapshot independent of future attempts."""
    return [call.copy() for call in (_calls.get() or ())]
