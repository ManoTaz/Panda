"""Recent conversation and entity context window for Panda."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from typing import Any

from panda.ai.base import ContextTurn


class ContextWindow:
    """Maintains bounded recent interaction turns and mutable entity references."""

    def __init__(self, max_turns: int = 8) -> None:
        self._max_turns = max(1, int(max_turns))
        self._turns: deque[ContextTurn] = deque(maxlen=self._max_turns)
        self._entities: dict[str, Any] = {}

    @property
    def max_turns(self) -> int:
        return self._max_turns

    def resize(self, max_turns: int) -> None:
        """Update maximum turn capacity while preserving the most recent turns."""
        new_max = max(1, int(max_turns))
        if new_max == self._max_turns:
            return
        self._max_turns = new_max
        self._turns = deque(self._turns, maxlen=new_max)

    def add_turn(
        self,
        user_text: str,
        assistant_message: str = "",
        actions_executed: list[str] | None = None,
        entities: dict[str, Any] | None = None,
    ) -> ContextTurn:
        """Record a completed interaction turn and merge any entity updates."""
        if entities:
            self.update_entities(entities)

        turn = ContextTurn(
            user_text=user_text,
            assistant_message=assistant_message,
            actions_executed=list(actions_executed or []),
            entities=dict(entities or {}),
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        self._turns.append(turn)
        return turn

    def update_entities(self, updates: dict[str, Any]) -> None:
        """Merge entity updates (e.g., last_app, last_music_query, last_site)."""
        for key, value in updates.items():
            if value is None:
                self._entities.pop(key, None)
            else:
                self._entities[key] = value

    def get_recent_turns(self) -> list[ContextTurn]:
        """Return recent turns ordered from oldest to newest."""
        return list(self._turns)

    def get_entities(self) -> dict[str, Any]:
        """Return a shallow copy of current tracked entities."""
        return dict(self._entities)

    def clear(self) -> None:
        """Clear all stored turns and tracked entities."""
        self._turns.clear()
        self._entities.clear()
