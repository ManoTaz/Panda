"""Faster-Whisper STT adapter and deterministic test mock."""

from __future__ import annotations

import inspect
import io
import logging
import math
from collections import deque
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from threading import Thread
from typing import TYPE_CHECKING, Any

from panda.audio.base import AudioResult
from panda.stt.base import (
    SpeechToTextEngine,
    STTUnavailableError,
    TranscriptionResult,
)

if TYPE_CHECKING:
    from panda.config import PandaConfig


DEFAULT_WHISPER_INITIAL_PROMPT = (
    "Comandos de voz em português brasileiro para o assistente Panda: "
    "abrir aplicativo, fechar, minimizar, maximizar, navegador, Chrome, Edge, "
    "Spotify, YouTube, Google, volume, silenciar, pesquisar, rotina, bloquear."
)


class FasterWhisperSTT(SpeechToTextEngine):
    """Speech-to-Text engine backed by `faster-whisper` (lazy-imported)."""

    def __init__(
        self,
        model_size: str = "small",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "pt",
        vad_filter: bool = True,
        beam_size: int = 5,
        initial_prompt: str | None = DEFAULT_WHISPER_INITIAL_PROMPT,
        vad_parameters: dict[str, int] | None = None,
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.effective_device = device
        self.effective_compute_type = compute_type
        self.language = language
        self.vad_filter = vad_filter
        self.beam_size = max(1, int(beam_size))
        self.initial_prompt = initial_prompt
        self.vad_parameters = vad_parameters or {"min_silence_duration_ms": 400, "speech_pad_ms": 250}
        self._model: Any = None
        self._warmup: Future[Any] | None = None

    def _use_cpu(self) -> None:
        self.effective_device = "cpu"
        self.effective_compute_type = "int8"
        self._model = None

    def _select_device(self) -> None:
        if self.effective_device == "cpu":
            return
        from panda.stt.cuda_runtime import prepare_cuda_runtime

        if self.effective_device == "cuda":
            prepare_cuda_runtime()
        if self.effective_device != "auto":
            return
        try:
            prepare_cuda_runtime()
            import ctranslate2

            if ctranslate2.get_cuda_device_count() > 0:
                supported = ctranslate2.get_supported_compute_types("cuda")
                choices = {
                    "auto": ("float16", "float32"),
                    "int8": ("int8_float32", "int8_float16", "int8"),
                }.get(self.compute_type, (self.compute_type,))
                for compute in choices:
                    if compute in supported:
                        self.effective_device = "cuda"
                        self.effective_compute_type = compute
                        return
        except Exception as exc:
            logging.getLogger(__name__).warning("CUDA indisponível: %s", exc)
        self._use_cpu()

    def _recover_cuda(self, exc: Exception) -> bool:
        if self.device != "auto" or self.effective_device != "cuda":
            return False
        markers = ("cuda", "cublas", "cudnn", "cufft", "curand", "out of memory", "dll")
        if not isinstance(exc, MemoryError) and not any(m in str(exc).lower() for m in markers):
            return False
        logging.getLogger(__name__).warning("Falha CUDA, usando CPU int8: %s", exc)
        self._use_cpu()
        return True

    def _create_model(self, *, local_only: bool = False) -> Any:
        self._select_device()
        try:
            from faster_whisper import WhisperModel
        except Exception as exc:
            raise STTUnavailableError(
                "Biblioteca 'faster-whisper' indisponível. "
                "Instale com 'pip install faster-whisper' (ou extra '.[voice]')."
            ) from exc

        options = {"local_files_only": True} if local_only else {}
        try:
            return WhisperModel(
                self.model_size, device=self.effective_device,
                compute_type=self.effective_compute_type, **options,
            )
        except Exception as exc:
            if not self._recover_cuda(exc):
                raise
        return WhisperModel(self.model_size, device="cpu", compute_type="int8", **options)

    def warm_up_local(self) -> None:
        """Overlap local model loading with microphone capture on the first turn."""
        if self._model is not None or self._warmup is not None:
            return
        future: Future[Any] = Future()

        def load() -> None:
            try:
                model = self._create_model(local_only=True)
            except Exception:
                # On a cache miss, leave downloads and error reporting to normal transcription.
                model = None
            future.set_result(model)

        thread = Thread(target=load, name="PandaWhisper", daemon=True)
        try:
            thread.start()
        except RuntimeError:
            return
        self._warmup = future

    @staticmethod
    def is_available() -> bool:
        try:
            import faster_whisper as _fw  # type: ignore[import-not-found]  # noqa: F401
        except Exception:
            return False
        return True

    def _load_model(self) -> Any:
        if self._warmup is not None:
            self._model = self._warmup.result()
            self._warmup = None
        if self._model is not None:
            return self._model
        try:
            self._model = self._create_model()
        except STTUnavailableError:
            raise
        except Exception as exc:
            raise STTUnavailableError(
                f"Falha ao carregar modelo Whisper '{self.model_size}': {exc}"
            ) from exc
        return self._model

    def transcribe(self, audio: AudioResult) -> TranscriptionResult:
        if audio.is_empty:
            return TranscriptionResult(
                text="",
                language=self.language,
                duration_ms=audio.duration_ms,
                segments=[],
                confidence=None,
            )

        try:
            return self._transcribe_once(audio)
        except STTUnavailableError as exc:
            if not self._recover_cuda(exc.__cause__ or exc):
                raise
        # Recria o stream e descarta segmentos parciais da tentativa na GPU.
        return self._transcribe_once(audio)

    def _transcribe_once(self, audio: AudioResult) -> TranscriptionResult:
        model = self._load_model()
        try:
            if audio.wav_bytes is None and audio.sample_rate == 16000 and audio.channels == 1:
                import numpy as np

                source = np.frombuffer(audio.pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
            else:
                source = io.BytesIO(audio.to_wav_bytes())
            transcribe_kwargs: dict[str, Any] = {
                "language": self.language,
                "vad_filter": self.vad_filter,
            }
            try:
                sig = inspect.signature(model.transcribe)
                params = sig.parameters
                has_varkw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
            except (TypeError, ValueError):
                params = {}
                has_varkw = True

            extra_opts: dict[str, Any] = {
                "beam_size": self.beam_size,
                "condition_on_previous_text": False,
            }
            if self.initial_prompt:
                extra_opts["initial_prompt"] = self.initial_prompt
            if self.vad_filter:
                extra_opts["vad_parameters"] = dict(self.vad_parameters)
            for key, val in extra_opts.items():
                if has_varkw or key in params:
                    transcribe_kwargs[key] = val

            segments_iter, info = model.transcribe(source, **transcribe_kwargs)
            segments_list: list[dict[str, Any]] = []
            texts: list[str] = []
            logprobs: list[float] = []

            for seg in segments_iter:
                seg_text = str(getattr(seg, "text", "")).strip()
                if seg_text:
                    texts.append(seg_text)
                avg_lp = getattr(seg, "avg_logprob", None)
                if isinstance(avg_lp, (int, float)):
                    logprobs.append(float(avg_lp))
                segments_list.append(
                    {
                        "start": float(getattr(seg, "start", 0.0) or 0.0),
                        "end": float(getattr(seg, "end", 0.0) or 0.0),
                        "text": seg_text,
                    }
                )
        except STTUnavailableError:
            raise
        except Exception as exc:
            raise STTUnavailableError(f"Erro durante transcrição Whisper: {exc}") from exc

        confidence: float | None = None
        if logprobs:
            mean_lp = sum(logprobs) / len(logprobs)
            confidence = round(min(1.0, max(0.0, math.exp(mean_lp))), 4)

        detected_lang = str(getattr(info, "language", self.language) or self.language)
        duration_s = float(getattr(info, "duration", 0.0) or 0.0)
        duration_ms = audio.duration_ms or int(duration_s * 1000)

        return TranscriptionResult(
            text=" ".join(texts).strip(),
            language=detected_lang,
            duration_ms=duration_ms,
            segments=segments_list,
            confidence=confidence,
        )


class MockSTTEngine(SpeechToTextEngine):
    """Deterministic STT engine solely for automated tests and local harnesses."""

    def __init__(
        self,
        responses: (
            str
            | TranscriptionResult
            | Iterable[str | TranscriptionResult]
            | Callable[[AudioResult], str | TranscriptionResult]
            | None
        ) = None,
        language: str = "pt",
    ) -> None:
        self.language = language
        self._callable: Callable[[AudioResult], str | TranscriptionResult] | None = None
        self._queue: deque[str | TranscriptionResult] = deque()
        self._default_text = ""

        if callable(responses):
            self._callable = responses
        elif isinstance(responses, (str, TranscriptionResult)):
            self._default_text = responses.text if isinstance(responses, TranscriptionResult) else responses
            self._queue.append(responses)
        elif responses is not None:
            for item in responses:
                self._queue.append(item)

    def push(self, response: str | TranscriptionResult) -> None:
        self._queue.append(response)

    def transcribe(self, audio: AudioResult) -> TranscriptionResult:
        if self._callable is not None:
            res = self._callable(audio)
        elif self._queue:
            res = self._queue.popleft()
        else:
            res = self._default_text

        if isinstance(res, TranscriptionResult):
            return res
        return TranscriptionResult(
            text=str(res),
            language=self.language,
            duration_ms=audio.duration_ms,
            segments=[{"start": 0.0, "end": audio.duration_ms / 1000.0, "text": str(res)}]
            if str(res)
            else [],
            confidence=1.0 if str(res) else None,
        )


def create_stt_engine(config: PandaConfig) -> SpeechToTextEngine:
    """Create the configured Speech-to-Text engine."""
    return FasterWhisperSTT(
        model_size=config.whisper_model,
        device=config.whisper_device,
        compute_type=config.whisper_compute_type,
        language=config.whisper_language,
        vad_filter=True,
    )
