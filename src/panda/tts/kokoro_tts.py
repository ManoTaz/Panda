"""Kokoro-ONNX local neural TTS engine (pt-BR support via `kokoro-onnx`)."""

from __future__ import annotations

import io
import re
import threading

import importlib.util
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

from panda.tts.base import TTSResult, TTSUnavailableError, TextToSpeechEngine
from panda.tts.piper_tts import _measure_wav_duration_ms, _play_wav_file

PIPOCA = "Pipoca Original"
KOKORO_PTBR_VOICES: tuple[str, ...] = (PIPOCA, "pf_dora", "pm_alex", "pm_santa")


def _speech_parts(text: str):
    """Start at a natural boundary, keeping short abbreviations together."""
    for sentence in re.split(r"(?<!\bSr\.)(?<!\bSra\.)(?<!\bDr\.)(?<!\bDra\.)(?<=[.!?])\s+|\n+", text):
        if not any(c.isalnum() for c in sentence):
            continue
        while len(sentence) > 120:
            cut = max(sentence.rfind(mark, 30, 115) for mark in (", ", "; ", ": "))
            if cut < 0:
                cut = sentence.rfind(" ", 0, 82)
            if cut < 0:
                break
            yield sentence[:cut + 1].strip()
            sentence = sentence[cut + 1:].strip()
        if sentence:
            yield sentence


def _pipoca(kokoro: Any, text: str, speed: float, lang: str, stop: threading.Event):
    import numpy as np

    style = (0.71 * kokoro.get_voice_style("pf_dora")
             + 0.29 * kokoro.get_voice_style("af_bella")).astype("float32")
    chunks = []
    for phrase in re.split(r"(?<=[!?])\s+", text):
        if stop.is_set():
            return None
        # Keep the original attack, including quiet consonants. Kokoro normally
        # trims both ends, which previously compounded our own silence cut.
        options = {"trim": False} if hasattr(kokoro, "create_timed") else {}
        audio, rate = kokoro.create(phrase, voice=style, speed=0.89 * speed, lang=lang, **options)
        active = np.flatnonzero(abs(audio) > 0.0005)
        if not active.size:
            continue
        audio = audio[:active[-1] + int(rate * .055)]
        if phrase.endswith("?"):
            curve, pause = [-1, 0, 4], 180
        elif len(phrase) <= 8:
            curve, pause = [1, 4, -1], 155
        elif len(phrase) <= 25:
            curve, pause = [1, -1, 2, 0, -2], 115
        else:
            curve, pause = [0, 2, -1, 0, 3, -2], 160
        # Resample with a changing pitch in semitones, as in the original demo.
        pitch = 5.5 + np.interp(np.arange(len(audio)), np.linspace(0, len(audio), len(curve)), curve)
        timeline = np.cumsum(2 ** (-pitch / 12))
        voiced = np.interp(np.arange(int(timeline[-1])), timeline, audio)
        if not voiced.size:
            continue
        voiced *= min(3, 0.115 / (np.mean(voiced ** 2) ** 0.5 + 1e-7))
        voiced[-240:] *= np.linspace(1, 0, min(240, voiced.size))
        chunks.extend([voiced, np.zeros(int(rate * pause / 1000))])
    if not chunks:
        raise TTSUnavailableError("Kokoro retornou áudio silencioso.")
    return np.tanh(np.concatenate(chunks[:-1]) * 1.35) * (31000 / 32767), rate

KOKORO_MODEL_FILENAMES: dict[str, str] = {
    "int8": "kokoro-v1.0.int8.onnx",
    "fp16": "kokoro-v1.0.fp16.onnx",
    "fp32": "kokoro-v1.0.onnx",
}
KOKORO_VOICES_FILENAME = "voices-v1.0.bin"

KOKORO_RELEASE_BASE_URL = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
)


def default_kokoro_models_dir(data_dir: Path) -> Path:
    """Retorna o diretório padrão para armazenar modelos do Kokoro."""
    return data_dir / "models" / "kokoro"


def resolve_kokoro_paths(
    model_path: Path | str | None,
    voices_path: Path | str | None,
    data_dir: Path | None = None,
) -> tuple[Path | None, Path | None]:
    """Resolve caminhos explícitos ou autodetectados em `<data_dir>/models/kokoro`."""
    resolved_model = Path(model_path) if model_path is not None else None
    resolved_voices = Path(voices_path) if voices_path is not None else None

    if data_dir is not None:
        base = default_kokoro_models_dir(data_dir)
        if resolved_model is None:
            for fname in (
                KOKORO_MODEL_FILENAMES["int8"],
                KOKORO_MODEL_FILENAMES["fp16"],
                KOKORO_MODEL_FILENAMES["fp32"],
            ):
                candidate = base / fname
                if candidate.is_file():
                    resolved_model = candidate
                    break
        if resolved_voices is None:
            candidate_voices = base / KOKORO_VOICES_FILENAME
            if candidate_voices.is_file():
                resolved_voices = candidate_voices

    return resolved_model, resolved_voices


def download_kokoro_models(
    target_dir: Path,
    variant: str = "int8",
    *,
    timeout_s: float = 120.0,
) -> tuple[Path, Path]:
    """Baixa o modelo Kokoro e `voices-v1.0.bin` para `target_dir`."""
    import httpx

    if variant not in KOKORO_MODEL_FILENAMES:
        raise ValueError(f"Variante Kokoro desconhecida: {variant}")

    target_dir.mkdir(parents=True, exist_ok=True)
    model_filename = KOKORO_MODEL_FILENAMES[variant]
    model_dest = target_dir / model_filename
    voices_dest = target_dir / KOKORO_VOICES_FILENAME

    downloads = [
        (f"{KOKORO_RELEASE_BASE_URL}/{model_filename}", model_dest),
        (f"{KOKORO_RELEASE_BASE_URL}/{KOKORO_VOICES_FILENAME}", voices_dest),
    ]

    with httpx.Client(follow_redirects=True, timeout=timeout_s) as client:
        for url, dest in downloads:
            if dest.is_file() and dest.stat().st_size > 0:
                continue
            tmp_dest = dest.with_suffix(dest.suffix + ".part")
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with open(tmp_dest, "wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        if chunk:
                            fh.write(chunk)
            tmp_dest.replace(dest)

    return model_dest, voices_dest


def _write_pcm16_wav(samples: Any, sample_rate: int, output_wav: Path | io.BytesIO) -> None:
    """Converte array float32 [-1, 1] em WAV PCM 16-bit mono."""
    import numpy as np

    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        raise TTSUnavailableError("Kokoro retornou áudio vazio.")
    clipped = np.clip(arr, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)

    with wave.open(str(output_wav) if isinstance(output_wav, Path) else output_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate) if sample_rate > 0 else 24000)
        wf.writeframes(pcm16.tobytes())


class KokoroTTSEngine(TextToSpeechEngine):
    """Engine TTS local neural usando `kokoro-onnx` com suporte a pt-BR."""

    def __init__(
        self,
        model_path: Path | str | None = None,
        voices_path: Path | str | None = None,
        *,
        data_dir: Path | None = None,
        voice: str = PIPOCA,
        lang: str = "pt-br",
        speed: float = 1.0,
        player: Callable[[Path], None] | None = None,
        kokoro_factory: Callable[[str, str], Any] | None = None,
    ) -> None:
        resolved_model, resolved_voices = resolve_kokoro_paths(
            model_path,
            voices_path,
            data_dir=data_dir,
        )
        self._interrupt = threading.Event()
        self._load_lock = threading.Lock()
        self._channel = None
        self.model_path = resolved_model
        self.data_dir = data_dir
        self.voices_path = resolved_voices
        self.voice = (voice or "").strip() or PIPOCA
        self.lang = (lang or "pt-br").strip()
        self.speed = float(speed)
        self._player = player or _play_wav_file
        self._kokoro_factory = kokoro_factory
        self._instance: Any = None

    def is_available(self) -> bool:
        if self._kokoro_factory is None and importlib.util.find_spec("kokoro_onnx") is None:
            return False
        if self.model_path is None or not self.model_path.is_file():
            return False
        if self.voices_path is None or not self.voices_path.is_file():
            return False
        return True

    def _get_kokoro(self) -> Any:
        with self._load_lock:
            return self._load_model()

    def preload(self) -> None:
        if not self.is_available() or self._instance is not None:
            return

        def load():
            try:
                self._get_kokoro()
            except Exception:
                # Retry on demand, where normal TTS error reporting applies.
                pass
        threading.Thread(target=load, name="Kokoro-preload", daemon=True).start()

    def _load_model(self) -> Any:
        if self._instance is not None:
            return self._instance

        if self.model_path is None or not self.model_path.is_file():
            raise TTSUnavailableError(
                "Modelo Kokoro (.onnx) não configurado ou não encontrado."
            )
        if self.voices_path is None or not self.voices_path.is_file():
            raise TTSUnavailableError(
                "Arquivo de vozes Kokoro (voices-v1.0.bin) não configurado ou não encontrado."
            )

        if self._kokoro_factory is not None:
            self._instance = self._kokoro_factory(str(self.model_path), str(self.voices_path))
            return self._instance

        if importlib.util.find_spec("kokoro_onnx") is None:
            raise TTSUnavailableError(
                "Biblioteca 'kokoro-onnx' não está instalada. Instale com 'pip install kokoro-onnx'."
            )

        from kokoro_onnx import Kokoro  # type: ignore[import-not-found]

        self._instance = Kokoro(str(self.model_path), str(self.voices_path))
        return self._instance

    def interrupt(self) -> None:
        self._interrupt.set()
        channel = self._channel
        if channel is not None:
            channel.stop()

    def _synthesize(self, kokoro, text):
        if self.voice == PIPOCA:
            return _pipoca(kokoro, text, self.speed, self.lang, self._interrupt)
        return kokoro.create(text, voice=self.voice, speed=self.speed, lang=self.lang)

    def _stream(self, kokoro, text: str) -> TTSResult | None:
        """SDL plays one buffer while the next one is synthesized on this worker."""
        import numpy as np

        try:
            from pygame import mixer
            if not mixer.get_init():
                mixer.init()
        except Exception:
            return None
        channel = None
        duration = 0
        try:
            for part in _speech_parts(text):
                if self._interrupt.is_set():
                    break
                try:
                    generated = self._synthesize(kokoro, part)
                except Exception as exc:
                    raise TTSUnavailableError(f"Falha ao sintetizar voz com Kokoro: {exc}") from exc
                if generated is None or self._interrupt.is_set():
                    break
                samples, rate = generated
                if channel is None:
                    # Allow the endpoint to wake up without sacrificing phonemes.
                    samples = np.pad(samples, (int(rate * .15), 0))
                with io.BytesIO() as buf:
                    _write_pcm16_wav(samples, rate, buf)
                    buf.seek(0)
                    sound = mixer.Sound(file=buf)
                if channel is None:
                    if self._interrupt.is_set():
                        break
                    channel = self._channel = sound.play()
                    if channel is None:
                        return None
                else:
                    while channel.get_queue() is not None and not self._interrupt.wait(.01):
                        pass
                    if self._interrupt.is_set():
                        break
                    channel.queue(sound)
                duration += int(len(samples) * 1000 / rate)
            # SDL may briefly report idle while switching queued buffers.
            # Wait for a stable end before letting the microphone resume.
            idle_checks = 0
            while channel is not None and idle_checks < 4 and not self._interrupt.wait(.01):
                if channel.get_busy() or channel.get_queue() is not None:
                    idle_checks = 0
                else:
                    idle_checks += 1
        except Exception as exc:
            if channel is None and not isinstance(exc, TTSUnavailableError):
                return None
            if channel is not None:
                channel.stop()
            raise TTSUnavailableError(f"Falha na fala do Kokoro: {exc}") from exc
        finally:
            self._channel = None
            if channel is not None and self._interrupt.is_set():
                channel.stop()
        return TTSResult(spoken=duration > 0 and not self._interrupt.is_set(),
                         backend="kokoro", text=text, duration_ms=duration)

    def speak(self, text: str) -> TTSResult:
        self._interrupt.clear()
        clean_text = text.strip()
        if not clean_text:
            return TTSResult(spoken=False, backend="kokoro", text=text, duration_ms=0)

        kokoro = self._get_kokoro()
        if self._player is _play_wav_file:
            streamed = self._stream(kokoro, clean_text)
            if streamed is not None:
                return streamed

        with tempfile.NamedTemporaryFile(dir=self.data_dir, suffix=".wav", delete=False) as tmp:
            wav_path = Path(tmp.name)

        try:
            try:
                result = self._synthesize(kokoro, clean_text)
                if result is None:
                    return TTSResult(spoken=False, backend="kokoro", text=text, duration_ms=0)
                samples, sample_rate = result
                if self._player is _play_wav_file:
                    import numpy as np
                    samples = np.pad(samples, (int(sample_rate * .15), 0))
            except Exception as exc:
                raise TTSUnavailableError(f"Falha ao sintetizar voz com Kokoro: {exc}") from exc

            _write_pcm16_wav(samples, int(sample_rate), wav_path)
            duration_ms = _measure_wav_duration_ms(wav_path)
            if not self._interrupt.is_set():
                if self._player is _play_wav_file:
                    _play_wav_file(wav_path, self._interrupt)
                else:
                    self._player(wav_path)
            return TTSResult(
                spoken=True,
                backend="kokoro",
                text=clean_text,
                duration_ms=duration_ms,
            )
        finally:
            try:
                wav_path.unlink(missing_ok=True)
            except OSError:
                pass
