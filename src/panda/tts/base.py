"""Base types and abstract interface for Text-to-Speech engines."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from pydantic import BaseModel


class TTSUnavailableError(RuntimeError):
    """Raised when the configured TTS engine or audio output is unavailable."""


class TTSResult(BaseModel):
    """Result of a TTS speech attempt."""

    spoken: bool
    backend: str
    text: str
    duration_ms: int = 0
    audio_path: Path | None = None
    error: str | None = None


class TextToSpeechEngine(ABC):
    """Abstract base class for Text-to-Speech engines."""

    @abstractmethod
    def speak(self, text: str) -> TTSResult:
        """Speak the given text aloud and return a TTSResult."""


class NullTTSEngine(TextToSpeechEngine):
    """Silent/no-op TTS engine used when speech output is disabled or unavailable."""

    def speak(self, text: str) -> TTSResult:
        return TTSResult(
            spoken=False,
            backend="null",
            text=text,
            duration_ms=0,
        )
