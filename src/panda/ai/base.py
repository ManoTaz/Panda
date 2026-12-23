"""Base schemas and abstract interface for AI command interpretation."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field

from panda.registry.schema import ToolCall


class ContextTurn(BaseModel):
    """A single previous interaction turn used for contextual resolution."""

    user_text: str
    assistant_message: str = ""
    actions_executed: list[str] = Field(default_factory=list)
    entities: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = ""


class InterpretationContext(BaseModel):
    """All contextual state passed to the AI command interpreter."""

    user_text: str
    personality: str = Field(default="", repr=False)
    recent_turns: list[ContextTurn] = Field(default_factory=list)
    other_tools: tuple[str, ...] = ()
    limited_catalog: frozenset[str] | None = None
    conversation_active: bool = False
    proactivity_level: Literal["discreta", "equilibrada", "proativa"] = "equilibrada"
    preferences: dict[str, Any] = Field(default_factory=dict)
    available_apps: list[str] = Field(default_factory=list)
    available_sites: list[str] = Field(default_factory=list)
    available_routines: list[str] = Field(default_factory=list)
    memories: list[str] = Field(default_factory=list)
    recent_entities: dict[str, Any] = Field(default_factory=dict)
    clarification_history: list[str] = Field(default_factory=list)
    tool_observations: list[str] = Field(default_factory=list)
    runtime_status: str = ""


class ExecuteActions(BaseModel):
    """Interpreter result instructing the orchestrator to validate and execute tool calls."""

    kind: Literal["execute"] = "execute"
    calls: list[ToolCall]
    assistant_message: str | None = None


class ClarificationRequired(BaseModel):
    """Interpreter result requesting clarification from the user before acting."""

    kind: Literal["clarification"] = "clarification"
    question: str
    options: list[str] = Field(default_factory=list)
    missing_slots: list[str] = Field(default_factory=list)


AvatarEmotion = Literal["neutral", "proud", "curious", "shy", "worried", "excited"]


class DirectReply(BaseModel):
    """Interpreter result containing a direct pt-BR conversational reply."""

    kind: Literal["reply"] = "reply"
    expects_reply: bool | None = None
    end_session: bool = False
    emotion: AvatarEmotion = "neutral"
    message: str


class InterpretationError(BaseModel):
    """Interpreter result representing a structured AI/transport/parsing failure."""

    kind: Literal["error"] = "error"
    code: str
    message: str
    raw_output: str | None = None


AIInterpretation = Annotated[
    Union[ExecuteActions, ClarificationRequired, DirectReply, InterpretationError],
    Field(discriminator="kind"),
]


class CommandInterpreter(ABC):
    """Abstract base class for intent/tool-call interpreters."""

    @abstractmethod
    def interpret(
        self,
        ctx: InterpretationContext,
        tools: list[dict[str, Any]],
    ) -> AIInterpretation:
        """Interpret the user's command given context and available tool schemas."""
