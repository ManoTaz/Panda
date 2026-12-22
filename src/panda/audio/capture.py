"""Audio capture backend implementations (sounddevice, QtMultimedia, buffer)."""

from __future__ import annotations

import logging
import math
import struct
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any

from panda.audio.base import (
    AudioCaptureBackend,
    AudioCaptureError,
    AudioDeviceInfo,
    AudioResult,
)

if TYPE_CHECKING:
    from panda.config import PandaConfig

logger = logging.getLogger(__name__)


def _rms_int16(pcm_bytes: bytes) -> float:
    """Compute RMS amplitude of little-endian 16-bit signed PCM bytes."""
    n_samples = len(pcm_bytes) // 2
    if n_samples == 0:
        return 0.0
    samples = struct.unpack(f"<{n_samples}h", pcm_bytes[: n_samples * 2])
    mean_sq = sum(s * s for s in samples) / n_samples
    return math.sqrt(mean_sq)


def _to_pcm_bytes(indata: Any) -> bytes:
    """Convert raw buffer/ndarray/bytes from sounddevice into bytes."""
    if isinstance(indata, (bytes, bytearray)):
        return bytes(indata)
    if hasattr(indata, "tobytes"):
        return indata.tobytes()
    return bytes(indata)


class SoundDeviceCapture(AudioCaptureBackend):
    """Microphone capture using `sounddevice` (lazy-imported)."""

    def __init__(
        self,
        device: int | str | None = None,
        sample_rate: int = 16000,
        max_seconds: float = 12.0,
        silence_timeout_s: float = 1.5,
        silence_threshold: float = 350.0,
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.max_seconds = max_seconds
        self.silence_timeout_s = silence_timeout_s
        self.input_level = 0.0
        self.silence_threshold = silence_threshold
        self.cancel_event: threading.Event | None = None
        self.on_capture_ready: Any = None
        self.on_speech_start: Any = None
        self._lock = threading.Lock()
        self._stream: Any = None
        self._chunks: list[bytes] = []
        self._capturing = False

    @staticmethod
    def _import_sounddevice() -> Any:
        try:
            import sounddevice as sd  # type: ignore[import-not-found]
        except Exception as exc:
            raise AudioCaptureError(
                "Biblioteca 'sounddevice' não está instalada. "
                "Instale com 'pip install sounddevice' ou use QtAudioCapture."
            ) from exc
        return sd

    def list_input_devices(self) -> list[AudioDeviceInfo]:
        sd = self._import_sounddevice()
        try:
            devices = sd.query_devices()
        except Exception as exc:
            raise AudioCaptureError(f"Falha ao listar dispositivos de áudio: {exc}") from exc

        default_in: int | None = None
        try:
            default_dev = getattr(sd.default, "device", None)
            if isinstance(default_dev, (list, tuple)) and len(default_dev) >= 1:
                default_in = default_dev[0]
            elif isinstance(default_dev, int):
                default_in = default_dev
        except Exception:
            default_in = None

        result: list[AudioDeviceInfo] = []
        for idx, dev in enumerate(devices):
            max_in = int(dev.get("max_input_channels", 0) or 0)
            if max_in <= 0:
                continue
            result.append(
                AudioDeviceInfo(
                    index=idx,
                    name=str(dev.get("name", f"Device {idx}")),
                    max_input_channels=max_in,
                    default_sample_rate=float(dev.get("default_samplerate", self.sample_rate) or self.sample_rate),
                    is_default=(idx == default_in),
                )
            )
        return result

    def capture_utterance(
        self,
        max_seconds: float | None = None,
        silence_timeout_s: float | None = None,
        start_timeout_s: float | None = None,
    ) -> AudioResult:
        sd = self._import_sounddevice()
        max_s = self.max_seconds if max_seconds is None else max_seconds
        silence_s = self.silence_timeout_s if silence_timeout_s is None else silence_timeout_s
        block_duration_s = 0.1
        blocksize = max(160, int(self.sample_rate * block_duration_s))

        collected: list[bytes] = []
        speech_started = False
        last_voice_time = time.monotonic()
        start_time = last_voice_time

        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                device=self.device,
                blocksize=blocksize,
            ) as stream:
                if self.on_capture_ready:
                    self.on_capture_ready()
                while self.cancel_event is None or not self.cancel_event.is_set():
                    now = time.monotonic()
                    deadline = max_s if speech_started or start_timeout_s is None else start_timeout_s
                    if now - start_time >= deadline:
                        break
                    data, _overflowed = stream.read(blocksize)
                    chunk = _to_pcm_bytes(data)
                    if not chunk:
                        continue
                    collected.append(chunk)
                    rms = _rms_int16(chunk)
                    self.input_level = min(1.0, rms / 2400)
                    if rms >= self.silence_threshold:
                        if not speech_started:
                            if start_timeout_s is not None:
                                start_time = now
                                del collected[:-3]
                            cb = self.on_speech_start
                            if callable(cb):
                                try:
                                    cb()
                                except Exception:
                                    pass
                        speech_started = True
                        last_voice_time = now
                    elif speech_started and (now - last_voice_time >= silence_s):
                        break
        except AudioCaptureError:
            raise
        except Exception as exc:
            raise AudioCaptureError(f"Erro durante captura de áudio via sounddevice: {exc}") from exc

        if (self.cancel_event is not None or start_timeout_s is not None) and not speech_started:
            return AudioResult.from_pcm(b"", sample_rate=self.sample_rate)
        return AudioResult.from_pcm(b"".join(collected), sample_rate=self.sample_rate, channels=1)

    def start_capture(self) -> None:
        sd = self._import_sounddevice()
        with self._lock:
            if self._capturing:
                return
            self._chunks = []

            def _callback(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
                chunk = _to_pcm_bytes(indata)
                if chunk:
                    with self._lock:
                        if self._capturing:
                            self._chunks.append(chunk)

            try:
                stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="int16",
                    device=self.device,
                    callback=_callback,
                )
                stream.start()
            except Exception as exc:
                raise AudioCaptureError(f"Falha ao iniciar captura via sounddevice: {exc}") from exc

            self._stream = stream
            self._capturing = True

    def stop_capture(self) -> AudioResult:
        with self._lock:
            if not self._capturing:
                return AudioResult.from_pcm(b"", sample_rate=self.sample_rate, channels=1)
            self._capturing = False
            stream = self._stream
            self._stream = None
            chunks = list(self._chunks)
            self._chunks = []

        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception as exc:
                logger.warning("Erro ao fechar stream sounddevice: %s", exc)

        return AudioResult.from_pcm(b"".join(chunks), sample_rate=self.sample_rate, channels=1)


class QtAudioCapture(AudioCaptureBackend):
    """Microphone capture using PySide6.QtMultimedia."""

    def __init__(
        self,
        device: int | str | None = None,
        sample_rate: int = 16000,
        max_seconds: float = 12.0,
        silence_timeout_s: float = 1.5,
        silence_threshold: float = 350.0,
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.max_seconds = max_seconds
        self.silence_timeout_s = silence_timeout_s
        self.input_level = 0.0
        self.silence_threshold = silence_threshold
        self.cancel_event: threading.Event | None = None
        self.on_capture_ready: Any = None
        self.on_speech_start: Any = None
        self._lock = threading.Lock()
        self._audio_source: Any = None
        self._io_device: Any = None
        self._chunks: list[bytes] = []
        self._capturing = False

    @staticmethod
    def _import_qt_multimedia() -> Any:
        try:
            from PySide6 import QtCore, QtMultimedia  # type: ignore[import-not-found]
        except Exception as exc:
            raise AudioCaptureError(
                "PySide6.QtMultimedia não está disponível neste ambiente."
            ) from exc
        return QtCore, QtMultimedia

    def _resolve_qt_device(self, qt_multimedia: Any) -> Any:
        inputs = qt_multimedia.QMediaDevices.audioInputs()
        if not inputs:
            raise AudioCaptureError("Nenhum dispositivo de entrada de áudio encontrado pelo QtMultimedia.")
        if self.device is None:
            default_dev = qt_multimedia.QMediaDevices.defaultAudioInput()
            if not default_dev.isNull():
                return default_dev
            return inputs[0]
        if isinstance(self.device, int):
            if 0 <= self.device < len(inputs):
                return inputs[self.device]
            raise AudioCaptureError(f"Índice de dispositivo Qt inválido: {self.device}")
        target = str(self.device).lower()
        for dev in inputs:
            if target in dev.description().lower() or str(dev.id()).lower() == target:
                return dev
        raise AudioCaptureError(f"Dispositivo de áudio não encontrado: {self.device}")

    def list_input_devices(self) -> list[AudioDeviceInfo]:
        _, qt_multimedia = self._import_qt_multimedia()
        inputs = qt_multimedia.QMediaDevices.audioInputs()
        default_dev = qt_multimedia.QMediaDevices.defaultAudioInput()
        default_id = bytes(default_dev.id()) if not default_dev.isNull() else b""

        devices: list[AudioDeviceInfo] = []
        for idx, dev in enumerate(inputs):
            pref = dev.preferredFormat()
            devices.append(
                AudioDeviceInfo(
                    index=idx,
                    name=dev.description(),
                    max_input_channels=max(1, int(dev.maximumChannelCount())),
                    default_sample_rate=float(pref.sampleRate() or self.sample_rate),
                    is_default=(bytes(dev.id()) == default_id),
                )
            )
        return devices

    def _build_format(self, qt_multimedia: Any) -> Any:
        fmt = qt_multimedia.QAudioFormat()
        fmt.setSampleRate(self.sample_rate)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(qt_multimedia.QAudioFormat.SampleFormat.Int16)
        return fmt

    def start_capture(self) -> None:
        _qt_core, qt_multimedia = self._import_qt_multimedia()
        with self._lock:
            if self._capturing:
                return
            device = self._resolve_qt_device(qt_multimedia)
            fmt = self._build_format(qt_multimedia)
            source = qt_multimedia.QAudioSource(device, fmt)
            io_dev = source.start()
            if io_dev is None:
                raise AudioCaptureError("Falha ao iniciar QAudioSource para captura de áudio.")
            self._audio_source = source
            self._io_device = io_dev
            self._chunks = []
            self._capturing = True

    def stop_capture(self) -> AudioResult:
        with self._lock:
            if not self._capturing:
                return AudioResult.from_pcm(b"", sample_rate=self.sample_rate, channels=1)
            self._capturing = False
            source = self._audio_source
            io_dev = self._io_device
            self._audio_source = None
            self._io_device = None
            chunks = list(self._chunks)
            self._chunks = []

        if io_dev is not None:
            try:
                remaining = bytes(io_dev.readAll())
                if remaining:
                    chunks.append(remaining)
            except Exception:
                pass
        if source is not None:
            try:
                source.stop()
            except Exception as exc:
                logger.warning("Erro ao parar QAudioSource: %s", exc)

        return AudioResult.from_pcm(b"".join(chunks), sample_rate=self.sample_rate, channels=1)

    def capture_utterance(
        self,
        max_seconds: float | None = None,
        silence_timeout_s: float | None = None,
        start_timeout_s: float | None = None,
    ) -> AudioResult:
        qt_core, _ = self._import_qt_multimedia()
        max_s = self.max_seconds if max_seconds is None else max_seconds
        silence_s = self.silence_timeout_s if silence_timeout_s is None else silence_timeout_s

        self.start_capture()
        collected: list[bytes] = []
        speech_started = False
        start_time = time.monotonic()
        last_voice_time = start_time

        try:
            if self.on_capture_ready:
                self.on_capture_ready()
            app = qt_core.QCoreApplication.instance()
            while self.cancel_event is None or not self.cancel_event.is_set():
                now = time.monotonic()
                deadline = max_s if speech_started or start_timeout_s is None else start_timeout_s
                if now - start_time >= deadline:
                    break
                if app is not None:
                    app.processEvents()
                io_dev = self._io_device
                if io_dev is not None:
                    available = bytes(io_dev.readAll())
                    if available:
                        collected.append(available)
                        rms = _rms_int16(available)
                        self.input_level = min(1.0, rms / 2400)
                        if rms >= self.silence_threshold:
                            if not speech_started:
                                if start_timeout_s is not None:
                                    start_time = now
                                    del collected[:-3]
                                cb = self.on_speech_start
                                if callable(cb):
                                    try:
                                        cb()
                                    except Exception:
                                        pass
                            speech_started = True
                            last_voice_time = now
                if speech_started and (now - last_voice_time >= silence_s):
                    break
                time.sleep(0.05)
        finally:
            tail = self.stop_capture()
            tail_pcm = tail.to_pcm_bytes()
            if tail_pcm:
                collected.append(tail_pcm)

        if (self.cancel_event is not None or start_timeout_s is not None) and not speech_started:
            return AudioResult.from_pcm(b"", sample_rate=self.sample_rate)
        return AudioResult.from_pcm(b"".join(collected), sample_rate=self.sample_rate, channels=1)


class BufferCapture(AudioCaptureBackend):
    """Deterministic in-memory audio capture backend for tests and harnesses."""

    def __init__(
        self,
        audio: AudioResult | bytes | None = None,
        sample_rate: int = 16000,
    ) -> None:
        self.sample_rate = sample_rate
        self._queue: deque[AudioResult] = deque()
        self._active = False
        self._devices = [
            AudioDeviceInfo(
                index=0,
                name="Buffer Virtual Microphone",
                max_input_channels=1,
                default_sample_rate=float(sample_rate),
                is_default=True,
            )
        ]
        if audio is not None:
            self.push(audio)

    def push(self, audio: AudioResult | bytes) -> None:
        """Enqueue a pre-recorded AudioResult, WAV bytes, or raw PCM bytes."""
        if isinstance(audio, AudioResult):
            self._queue.append(audio)
        elif isinstance(audio, (bytes, bytearray)):
            raw = bytes(audio)
            if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
                self._queue.append(AudioResult.from_wav(raw))
            else:
                self._queue.append(AudioResult.from_pcm(raw, sample_rate=self.sample_rate))
        else:
            raise TypeError(f"Unsupported audio payload type: {type(audio)!r}")

    def list_input_devices(self) -> list[AudioDeviceInfo]:
        return list(self._devices)

    def capture_utterance(
        self,
        max_seconds: float | None = None,
        silence_timeout_s: float | None = None,
        start_timeout_s: float | None = None,
    ) -> AudioResult:
        if not self._queue:
            raise AudioCaptureError("BufferCapture não possui áudio enfileirado.")
        return self._queue.popleft()

    def start_capture(self) -> None:
        self._active = True

    def stop_capture(self) -> AudioResult:
        if not self._active:
            return AudioResult.from_pcm(b"", sample_rate=self.sample_rate)
        self._active = False
        if not self._queue:
            return AudioResult.from_pcm(b"", sample_rate=self.sample_rate)
        return self._queue.popleft()


WavBufferCapture = BufferCapture


def create_audio_capture(config: PandaConfig) -> AudioCaptureBackend:
    """Create the best available audio capture backend for the configured runtime."""
    try:
        import sounddevice as _sd  # type: ignore[import-not-found]  # noqa: F401

        return SoundDeviceCapture(
            device=config.audio_input_device,
            sample_rate=config.audio_sample_rate,
            max_seconds=config.audio_max_seconds,
            silence_timeout_s=config.audio_silence_timeout_s,
        )
    except Exception:
        pass

    try:
        from PySide6 import QtMultimedia as _qtm  # type: ignore[import-not-found]  # noqa: F401

        return QtAudioCapture(
            device=config.audio_input_device,
            sample_rate=config.audio_sample_rate,
            max_seconds=config.audio_max_seconds,
            silence_timeout_s=config.audio_silence_timeout_s,
        )
    except Exception as exc:
        raise AudioCaptureError(
            "Nenhum backend de captura de áudio disponível (sounddevice e PySide6.QtMultimedia ausentes)."
        ) from exc
