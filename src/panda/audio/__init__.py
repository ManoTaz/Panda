"""Audio capture abstractions and backends for Panda."""

from panda.audio.base import (
    AudioCaptureBackend,
    AudioCaptureError,
    AudioChunk,
    AudioDeviceInfo,
    AudioResult,
)
from panda.audio.capture import (
    BufferCapture,
    QtAudioCapture,
    SoundDeviceCapture,
    WavBufferCapture,
    create_audio_capture,
)

__all__ = [
    "AudioCaptureBackend",
    "AudioCaptureError",
    "AudioChunk",
    "AudioDeviceInfo",
    "AudioResult",
    "BufferCapture",
    "QtAudioCapture",
    "SoundDeviceCapture",
    "WavBufferCapture",
    "create_audio_capture",
]
