"""Speech-to-Text abstractions and engines for Panda."""

from panda.stt.base import (
    SpeechToTextEngine,
    STTUnavailableError,
    TranscriptionResult,
)
from panda.stt.faster_whisper_stt import (
    FasterWhisperSTT,
    MockSTTEngine,
    create_stt_engine,
)

__all__ = [
    "FasterWhisperSTT",
    "MockSTTEngine",
    "STTUnavailableError",
    "SpeechToTextEngine",
    "TranscriptionResult",
    "create_stt_engine",
]
