"""Detector local de palavra de ativação (VAD/RMS + Faster-Whisper)."""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from collections import deque
from typing import Any

from PySide6.QtCore import QThread, Signal

from panda.audio.capture import _rms_int16, _to_pcm_bytes

logger = logging.getLogger("panda.audio.wake_word")

_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_phrase(text: str) -> str:
    """Normaliza frase removendo acentos, pontuação e espaços extras."""
    cleaned = _strip_accents(text).casefold()
    cleaned = _PUNCT_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def parse_wake_words(raw: str) -> list[str]:
    """Converte string separada por vírgula em lista normalizada de wake words."""
    items: list[str] = []
    for part in (raw or "").split(","):
        norm = normalize_phrase(part)
        if norm and norm not in items:
            items.append(norm)
    return items or ["panda"]


def extract_wake_command(transcription: str, wake_words: list[str]) -> tuple[bool, str]:
    """Verifica se `transcription` contém alguma wake word e retorna `(matched, remainder)`."""
    raw_clean = " ".join((transcription or "").strip().split())
    if not raw_clean:
        return False, ""

    norm_full = normalize_phrase(raw_clean)
    if not norm_full:
        return False, ""

    sorted_words = sorted(wake_words, key=len, reverse=True)
    for ww in sorted_words:
        if not ww:
            continue
        pattern = re.compile(rf"(?:^|\b){re.escape(ww)}(?:\b|$)", re.IGNORECASE)
        match = pattern.search(norm_full)
        if match:
            after_norm = norm_full[match.end() :].strip()
            # Tenta preservar acentuação/pontuação original após a wake word quando possível
            raw_tokens = raw_clean.split()
            ww_count = len(ww.split())
            before_count = len(norm_full[: match.start()].strip().split()) if match.start() > 0 else 0
            remainder_tokens = raw_tokens[before_count + ww_count :]
            remainder = " ".join(remainder_tokens).lstrip(" ,.:;!?-").strip()
            if not remainder and after_norm:
                remainder = after_norm
            return True, remainder

    return False, ""


class WakeWordListener(QThread):
    """Thread em segundo plano que detecta fala via RMS e verifica wake word com Whisper."""

    wake_word_detected = Signal()
    command_detected = Signal(str)
    error_occurred = Signal(str)

    def __init__(
        self,
        *,
        wake_words: str = "panda, ei panda, ok panda",
        whisper_model: str = "tiny",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "pt",
        input_device: int | str | None = None,
        sample_rate: int = 16000,
        rms_threshold: float = 200.0,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._wake_words_raw = wake_words
        self._wake_words = parse_wake_words(wake_words)
        self._whisper_model_name = whisper_model or "tiny"
        self._device = device or "cpu"
        self._compute_type = compute_type or "int8"
        self._language = language or "pt"
        self._input_device = input_device
        self._sample_rate = int(sample_rate) if sample_rate > 0 else 16000
        self._rms_threshold = float(rms_threshold)

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._enabled = False
        self._paused = False
        self._model: Any = None
        self._model_key: tuple[str, str, str] | None = None

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)

    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = bool(paused)

    def update_settings(
        self,
        *,
        wake_words: str,
        whisper_model: str,
        device: str,
        compute_type: str,
        language: str,
        input_device: int | str | None,
        sample_rate: int,
    ) -> None:
        with self._lock:
            self._wake_words_raw = wake_words
            self._wake_words = parse_wake_words(wake_words)
            self._whisper_model_name = whisper_model or "tiny"
            self._device = device or "cpu"
            self._compute_type = compute_type or "int8"
            self._language = language or "pt"
            self._input_device = input_device
            self._sample_rate = int(sample_rate) if sample_rate > 0 else 16000

    def shutdown(self) -> None:
        self._stop_event.set()
        self.wait(3000)

    def _get_or_load_model(self) -> Any:
        key = (self._whisper_model_name, self._device, self._compute_type)
        if self._model is not None and self._model_key == key:
            return self._model
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]

        self._model = WhisperModel(
            self._whisper_model_name,
            device=self._device,
            compute_type=self._compute_type,
        )
        self._model_key = key
        return self._model

    def _transcribe_pcm(self, pcm_bytes: bytes) -> str:
        import numpy as np

        model = self._get_or_load_model()
        audio_i16 = np.frombuffer(pcm_bytes, dtype=np.int16)
        audio_f32 = audio_i16.astype(np.float32) / 32768.0
        wake_hint = ", ".join(self._wake_words)
        prompt = f"{wake_hint}. Comandos curtos em português brasileiro."
        segments, _ = model.transcribe(
            audio_f32,
            language=self._language,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 300, "speech_pad_ms": 200},
            beam_size=2,
            condition_on_previous_text=False,
            initial_prompt=prompt,
        )
        return " ".join(seg.text.strip() for seg in segments if getattr(seg, "text", "").strip())

    def run(self) -> None:
        try:
            import sounddevice as sd  # type: ignore[import-not-found]
        except Exception as exc:
            logger.warning("WakeWordListener indisponível (sounddevice ausente): %s", exc)
            return

        chunk_samples = max(480, int(self._sample_rate * 0.08))
        pre_roll: deque[bytes] = deque(maxlen=5)

        while not self._stop_event.is_set():
            with self._lock:
                active = self._enabled and not self._paused
                dev = self._input_device
                sr = self._sample_rate

            if not active:
                time.sleep(0.15)
                continue

            queue_chunks: deque[bytes] = deque()
            chunk_event = threading.Event()

            def _callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
                del frames, time_info, status
                queue_chunks.append(_to_pcm_bytes(indata))
                chunk_event.set()

            captured_pcm: bytes | None = None
            try:
                with sd.RawInputStream(
                    samplerate=sr,
                    channels=1,
                    dtype="int16",
                    blocksize=chunk_samples,
                    device=dev,
                    callback=_callback,
                ):
                    speech_chunks: list[bytes] = []
                    in_speech = False
                    silence_chunks = 0
                    max_speech_chunks = max(10, int(2.2 * sr / chunk_samples))
                    max_silence_chunks = max(3, int(0.45 * sr / chunk_samples))

                    while not self._stop_event.is_set():
                        with self._lock:
                            still_active = self._enabled and not self._paused
                            wake_words = list(self._wake_words)
                        if not still_active:
                            break

                        if not queue_chunks:
                            chunk_event.wait(timeout=0.1)
                            chunk_event.clear()
                            continue

                        chunk = queue_chunks.popleft()
                        rms = _rms_int16(chunk)

                        if not in_speech:
                            pre_roll.append(chunk)
                            if rms >= self._rms_threshold:
                                in_speech = True
                                speech_chunks = list(pre_roll)
                                silence_chunks = 0
                        else:
                            speech_chunks.append(chunk)
                            if rms < self._rms_threshold:
                                silence_chunks += 1
                            else:
                                silence_chunks = 0

                            if silence_chunks >= max_silence_chunks or len(speech_chunks) >= max_speech_chunks:
                                captured_pcm = b"".join(speech_chunks)
                                pre_roll.clear()
                                break
            except Exception as exc:
                logger.warning("Falha ao abrir microfone para wake word: %s", exc)
                self.error_occurred.emit(
                    f"Não foi possível iniciar a escuta contínua no microfone: {exc}"
                )
                with self._lock:
                    self._enabled = False
                time.sleep(0.5)
                continue

            if captured_pcm is None or self._stop_event.is_set():
                continue

            with self._lock:
                if not self._enabled or self._paused:
                    continue
                wake_words = list(self._wake_words)

            try:
                text = self._transcribe_pcm(captured_pcm)
            except Exception as exc:
                logger.warning("Erro no Whisper do wake word: %s", exc)
                self.error_occurred.emit(
                    f"Erro no reconhecimento contínuo: {exc}"
                )
                with self._lock:
                    self._enabled = False
                continue

            logger.info("WakeWord ouviu: %r", text)
            matched, remainder = extract_wake_command(text, wake_words)
            if matched:
                if remainder and len(remainder.split()) >= 2:
                    self.command_detected.emit(remainder)
                else:
                    self.wake_word_detected.emit()
                time.sleep(0.35)


__all__ = [
    "WakeWordListener",
    "extract_wake_command",
    "normalize_phrase",
    "parse_wake_words",
]
