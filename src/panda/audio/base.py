"""Base types and abstract interface for audio capture."""

from __future__ import annotations

import io
import wave
from abc import ABC, abstractmethod

from pydantic import BaseModel, Field


class AudioCaptureError(RuntimeError):
    """Raised when audio capture fails or no capture backend is available."""


class AudioDeviceInfo(BaseModel):
    """Metadata describing an audio input device."""

    index: int | str
    name: str
    max_input_channels: int
    default_sample_rate: float
    is_default: bool = False


class AudioChunk(BaseModel):
    """A single chunk of captured PCM audio."""

    data: bytes
    sample_rate: int = 16000
    channels: int = 1
    timestamp_ms: int = 0


class AudioResult(BaseModel):
    """Captured utterance audio in PCM 16-bit mono and/or WAV format."""

    pcm_bytes: bytes = b""
    wav_bytes: bytes | None = None
    sample_rate: int = 16000
    channels: int = 1
    duration_ms: int = 0

    @property
    def is_empty(self) -> bool:
        return len(self.to_pcm_bytes()) == 0

    def to_pcm_bytes(self) -> bytes:
        """Return raw PCM 16-bit frames, extracting from WAV if needed."""
        if self.pcm_bytes:
            return self.pcm_bytes
        if self.wav_bytes:
            with wave.open(io.BytesIO(self.wav_bytes), "rb") as wf:
                return wf.readframes(wf.getnframes())
        return b""

    def to_wav_bytes(self) -> bytes:
        """Return WAV-encoded bytes, wrapping PCM data if needed."""
        if self.wav_bytes is not None:
            return self.wav_bytes
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(self.channels)
            wf.setsampwidth(2)  # 16-bit PCM
            wf.setframerate(self.sample_rate)
            wf.writeframes(self.pcm_bytes)
        return buf.getvalue()

    @classmethod
    def from_pcm(
        cls,
        pcm_bytes: bytes,
        sample_rate: int = 16000,
        channels: int = 1,
    ) -> AudioResult:
        """Build an AudioResult from raw 16-bit PCM bytes."""
        bytes_per_sec = max(1, sample_rate * channels * 2)
        duration_ms = int((len(pcm_bytes) / bytes_per_sec) * 1000)
        result = cls(
            pcm_bytes=pcm_bytes,
            sample_rate=sample_rate,
            channels=channels,
            duration_ms=duration_ms,
        )
        result.wav_bytes = result.to_wav_bytes()
        return result

    @classmethod
    def from_wav(cls, wav_bytes: bytes) -> AudioResult:
        """Build an AudioResult from WAV-encoded bytes."""
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sample_rate = wf.getframerate()
            frames = wf.readframes(wf.getnframes())
        bytes_per_sec = max(1, sample_rate * channels * 2)
        duration_ms = int((len(frames) / bytes_per_sec) * 1000)
        return cls(
            pcm_bytes=frames,
            wav_bytes=wav_bytes,
            sample_rate=sample_rate,
            channels=channels,
            duration_ms=duration_ms,
        )


class AudioCaptureBackend(ABC):
    """Abstract base class for microphone / audio input capture backends."""

    @abstractmethod
    def list_input_devices(self) -> list[AudioDeviceInfo]:
        """List available audio input devices."""

    @abstractmethod
    def capture_utterance(
        self,
        max_seconds: float | None = None,
        silence_timeout_s: float | None = None,
    ) -> AudioResult:
        """Capture a single spoken utterance using VAD/silence detection."""

    @abstractmethod
    def start_capture(self) -> None:
        """Start continuous (push-to-talk) audio capture."""

    @abstractmethod
    def stop_capture(self) -> AudioResult:
        """Stop continuous audio capture and return the recorded audio."""
