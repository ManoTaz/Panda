"""Base types and abstract interface for Speech-to-Text engines."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

from panda.audio.base import AudioResult


class STTUnavailableError(RuntimeError):
    """Raised when the configured STT backend or model cannot be used."""


class TranscriptionResult(BaseModel):
    """Result of transcribing an audio utterance."""

    text: str
    language: str = "pt"
    duration_ms: int = 0
    segments: list[dict[str, Any]] = Field(default_factory=list)
    confidence: float | None = None


class SpeechToTextEngine(ABC):
    """Abstract base class for Speech-to-Text engines."""

    @abstractmethod
    def transcribe(self, audio: AudioResult) -> TranscriptionResult:
        """Transcribe captured audio into text."""
