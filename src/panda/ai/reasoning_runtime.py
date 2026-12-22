"""State isolated to a single voice/text turn and numeric Ollama telemetry."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic
from typing import Callable

from panda.ai.reasoning_metrics import record_metric


@dataclass
class Turn:
    cancelled: Callable[[], bool]
    validate: Callable
    request: str = ""
    retried: bool = False


current_turn: ContextVar[Turn | None] = ContextVar("reasoning_turn", default=None)


@contextmanager
def measure(task, payload, reason):
    started = monotonic()
    counts = {}
    try:
        yield counts
    finally:
        def count(key):
            n = counts.get(key)
            return n if type(n) is int and n >= 0 else None

        record_metric(model=payload["model"], task=task, reason=reason, think=payload["think"],
                      elapsed_ms=(monotonic() - started) * 1000,
                      input_tokens=count("prompt_eval_count"), output_tokens=count("eval_count"))
