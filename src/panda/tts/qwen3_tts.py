"""Backend Qwen3-TTS (VoiceDesign e 0.6B-Base Voice Clone) via worker `.venv-tts`.

Mantém o PyTorch isolado fora do `.venv` principal, faz streaming frase a frase
(com corte curto na 1ª frase para menor latência), cache local de frases curtas
(0 ms em repetições), warmup em background, `interrupt()` imediato e fallback
automático para Kokoro / SAPI.
"""

from __future__ import annotations

import atexit
import hashlib
import importlib.util
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from panda.tts.base import TextToSpeechEngine, TTSResult
from panda.tts.kokoro_tts import _speech_parts
from panda.tts.piper_tts import _play_wav_file

logger = logging.getLogger("panda.tts.qwen3")

DEFAULT_QWEN3_MODEL_ID = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
LIGHT_QWEN3_BASE_MODEL_ID = "Qwen/Qwen3-TTS-12Hz-0.6B-Base"
DEFAULT_QWEN3_INSTRUCT = (
    "A cheerful, expressive young Brazilian woman speaking native Brazilian Portuguese "
    "with a natural Brazilian accent, warm and crisp voice, lively and slightly playful "
    "tone, clear diction, no foreign accent."
)
MAX_CACHE_TEXT_CHARS = 80
MAX_CACHE_FILES = 100
FIRST_CHUNK_MAX_CHARS = 55


def _first_chunk_parts(text: str, *, max_first_chars: int = FIRST_CHUNK_MAX_CHARS) -> list[str]:
    """Corta a 1ª frase na primeira pontuação/vírgula (~55 chars) para falar mais cedo."""
    cleaned = " ".join((text or "").split()).strip()
    if not cleaned:
        return []
    parts = list(_speech_parts(cleaned)) or [cleaned]
    if len(cleaned) <= max_first_chars:
        return parts

    first = parts[0]
    if len(first) <= max_first_chars:
        return parts

    # Procura pontuação/vírgula próxima dentro de max_first_chars (+ margem curta).
    window = first[: max_first_chars + 15]
    split_match = None
    for m in re.finditer(r"[,;:!?—–]\s+", window):
        if m.end() >= 18:
            split_match = m
            if m.end() >= 35:
                break
    if split_match is not None:
        head = first[: split_match.end()].strip()
        tail = first[split_match.end() :].strip()
        if head and tail:
            return [head, tail, *parts[1:]]
    return parts


def _cache_key(model_id: str, voice_tag: str, text: str) -> str:
    norm = " ".join((text or "").strip().casefold().split())
    raw = f"{model_id}|{voice_tag}|{norm}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def resolve_qwen3_python(explicit_path: Path | str | None = None) -> Path | None:
    """Resolve o Python do ambiente `.venv-tts` (sem importar PyTorch no processo pai)."""
    if explicit_path is not None and str(explicit_path).strip():
        candidate = Path(explicit_path).expanduser()
        return candidate if candidate.is_file() else None

    repo_root = Path(__file__).resolve().parents[3]
    for rel in (
        Path(".venv-tts") / "Scripts" / "python.exe",
        Path(".venv-tts") / "bin" / "python",
    ):
        cand = repo_root / rel
        if cand.is_file():
            return cand

    cwd_cand = Path.cwd() / ".venv-tts" / "Scripts" / "python.exe"
    if cwd_cand.is_file():
        return cwd_cand

    if importlib.util.find_spec("qwen_tts") is not None:
        return Path(sys.executable)

    which_py = shutil.which("qwen3-python")
    if which_py:
        return Path(which_py)
    return None


def _default_worker_script() -> Path:
    here = Path(__file__).resolve().parent / "qwen3_worker.py"
    if here.is_file():
        return here
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "panda" / "tts" / "qwen3_worker.py"
        if bundled.is_file():
            return bundled
    cwd_script = Path.cwd() / "src" / "panda" / "tts" / "qwen3_worker.py"
    if cwd_script.is_file():
        return cwd_script
    return here


class _SubprocessWorkerClient:
    """Comunicação NDJSON thread-safe com o worker filho `.venv-tts`."""

    def __init__(
        self,
        python_exe: Path,
        *,
        model_id: str,
        device: str,
        default_instruct: str,
        ref_audio: str = "",
        ref_text: str = "",
        worker_script: Path | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        self.python_exe = python_exe
        self.model_id = model_id
        self.device = device
        self.default_instruct = default_instruct
        self.ref_audio = ref_audio
        self.ref_text = ref_text
        self.worker_script = worker_script or _default_worker_script()
        self.timeout_s = max(5.0, float(timeout_s))
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._last_stderr: list[str] = []

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "bufsize": 1,
            "shell": False,
        }
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        cmd = [
            str(self.python_exe),
            "-u",
            str(self.worker_script),
            "--model-id",
            self.model_id,
            "--device",
            self.device,
            "--default-instruct",
            self.default_instruct,
            "--ref-audio",
            self.ref_audio,
            "--ref-text",
            self.ref_text,
        ]
        self._proc = subprocess.Popen(cmd, **kwargs)
        self._last_stderr = []
        stderr = self._proc.stderr

        def _drain_stderr() -> None:
            if stderr is None:
                return
            try:
                for line in stderr:
                    self._last_stderr.append(line.rstrip())
                    if len(self._last_stderr) > 40:
                        del self._last_stderr[:-40]
            except Exception:
                pass

        threading.Thread(target=_drain_stderr, daemon=True).start()
        return self._proc

    def _send_and_read(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            proc = self._ensure_started()
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()

            result_box: list[dict[str, Any] | None] = []

            def _read_json_line() -> None:
                while True:
                    line = proc.stdout.readline()  # type: ignore[union-attr]
                    if not line:
                        result_box.append(None)
                        return
                    stripped = line.strip()
                    if not stripped.startswith("{"):
                        continue
                    try:
                        parsed = json.loads(stripped)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(parsed, dict):
                        result_box.append(parsed)
                        return

            reader = threading.Thread(target=_read_json_line, daemon=True)
            reader.start()
            reader.join(timeout=self.timeout_s)
            if reader.is_alive() or not result_box or result_box[0] is None:
                tail = " | ".join(self._last_stderr[-5:])
                self.close()
                suffix = f" ({tail})" if tail else ""
                raise TimeoutError(
                    f"Worker Qwen3-TTS demorou demais ou encerrou inesperadamente.{suffix}"
                )
            resp = result_box[0]
            if not resp.get("ok"):
                raise RuntimeError(str(resp.get("error") or "Erro desconhecido no worker Qwen3-TTS."))
            return resp

    def warmup(self, *, ref_audio: str = "", ref_text: str = "") -> dict[str, Any]:
        return self._send_and_read(
            {
                "cmd": "warmup",
                "ref_audio": ref_audio or self.ref_audio,
                "ref_text": ref_text or self.ref_text,
            }
        )

    def unload(self) -> dict[str, Any]:
        if self._proc is None or self._proc.poll() is not None:
            return {"ok": True, "unloaded": True}
        return self._send_and_read({"cmd": "unload"})

    def synthesize(
        self,
        text: str,
        instruct: str,
        out_wav: Path,
        *,
        ref_audio: str = "",
        ref_text: str = "",
    ) -> Path:
        resp = self._send_and_read(
            {
                "cmd": "synthesize",
                "text": text,
                "instruct": instruct,
                "ref_audio": ref_audio or self.ref_audio,
                "ref_text": ref_text or self.ref_text,
                "out_wav": str(out_wav),
            }
        )
        return Path(resp.get("out_wav") or out_wav)

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write('{"cmd": "quit"}\n')
                proc.stdin.flush()
                proc.wait(timeout=2.0)
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


class Qwen3TTSEngine(TextToSpeechEngine):
    """Engine TTS neural Qwen3-TTS com streaming, cache WAV, warmup e fallback seguro."""

    def __init__(
        self,
        *,
        python_path: Path | str | None = None,
        model_id: str = DEFAULT_QWEN3_MODEL_ID,
        voice_instruct: str = DEFAULT_QWEN3_INSTRUCT,
        ref_audio: Path | str | None = None,
        ref_text: str = "",
        device: str = "auto",
        data_dir: Path | None = None,
        cache_enabled: bool = True,
        idle_unload_s: int = 120,
        fallback_engine: TextToSpeechEngine | None = None,
        worker_client: Any | None = None,
        player: Callable[[Path, threading.Event], None] | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        self.python_path = resolve_qwen3_python(python_path)
        self.model_id = (model_id or DEFAULT_QWEN3_MODEL_ID).strip()
        self.voice_instruct = (voice_instruct or DEFAULT_QWEN3_INSTRUCT).strip()
        self.ref_audio = str(ref_audio).strip() if ref_audio else ""
        self.ref_text = (ref_text or "").strip()
        self.device = (device or "auto").strip()
        self.cache_enabled = bool(cache_enabled)
        self.idle_unload_s = max(0, int(idle_unload_s))
        self.cache_dir = (Path(data_dir) / "cache" / "qwen3_tts") if data_dir else None
        self.fallback_engine = fallback_engine
        self._player = player or (lambda p, ev: _play_wav_file(p, ev))
        self._interrupt = threading.Event()
        self._worker: Any = worker_client
        self._timeout_s = timeout_s
        self._closed = False
        self._idle_timer: threading.Timer | None = None
        atexit.register(self.close)

    def is_available(self) -> bool:
        return self._worker is not None or self.python_path is not None

    def _get_worker(self) -> Any:
        if self._worker is not None:
            return self._worker
        if self.python_path is None:
            raise RuntimeError("Python do ambiente .venv-tts não encontrado.")
        self._worker = _SubprocessWorkerClient(
            self.python_path,
            model_id=self.model_id,
            device=self.device,
            default_instruct=self.voice_instruct,
            ref_audio=self.ref_audio,
            ref_text=self.ref_text,
            timeout_s=self._timeout_s,
        )
        return self._worker

    def warm_up_async(self) -> None:
        """Carrega modelo e `voice_clone_prompt` em thread daemon sem travar a GUI."""
        if not self.is_available():
            return

        def _warm() -> None:
            try:
                worker = self._get_worker()
                if callable(getattr(worker, "warmup", None)):
                    worker.warmup(ref_audio=self.ref_audio, ref_text=self.ref_text)
            except Exception as exc:
                logger.debug("Warmup do Qwen3-TTS ignorado: %s", exc)

        threading.Thread(target=_warm, name="Qwen3TTS-warmup", daemon=True).start()

    def _cache_path_for(self, text: str, instruct: str) -> Path | None:
        if not self.cache_enabled or self.cache_dir is None or len(text) > MAX_CACHE_TEXT_CHARS:
            return None
        voice_tag = self.ref_audio if self.ref_audio else instruct
        key = _cache_key(self.model_id, voice_tag, text)
        return self.cache_dir / f"{key}.wav"

    def _prune_cache(self) -> None:
        if self.cache_dir is None or not self.cache_dir.exists():
            return
        files = sorted(
            self.cache_dir.glob("*.wav"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in files[MAX_CACHE_FILES:]:
            try:
                old.unlink(missing_ok=True)
            except OSError:
                pass

    def interrupt(self) -> None:
        self._interrupt.set()
        if self.fallback_engine is not None:
            try:
                self.fallback_engine.interrupt()
            except Exception:
                pass

    def _schedule_idle_unload(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None
        if self.idle_unload_s <= 0 or self._closed:
            return
        timer = threading.Timer(self.idle_unload_s, self.unload_model)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def unload_model(self) -> bool:
        """Descarrega o modelo do worker da GPU mantendo o cache WAV ativo."""
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None
        worker = self._worker
        if worker is None or not callable(getattr(worker, "unload", None)):
            return False
        try:
            worker.unload()
            return True
        except Exception as exc:
            logger.debug("Falha ao descarregar modelo Qwen3-TTS: %s", exc)
            return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None
        self._interrupt.set()
        worker = self._worker
        self._worker = None
        if worker is not None and hasattr(worker, "close"):
            try:
                worker.close()
            except Exception:
                pass

    def _fallback_speak(self, text: str, reason: str) -> TTSResult:
        logger.warning("Qwen3-TTS indisponível/falhou (%s); usando fallback.", reason)
        if self.fallback_engine is not None:
            return self.fallback_engine.speak(text)
        return TTSResult(spoken=False, text=text, backend="qwen3", error=reason)

    def speak(self, text: str, *, instruct_override: str | None = None) -> TTSResult:
        cleaned = " ".join((text or "").split()).strip()
        if not cleaned:
            return TTSResult(spoken=False, text="", backend="qwen3")

        instruct = (instruct_override or self.voice_instruct or DEFAULT_QWEN3_INSTRUCT).strip()
        self._interrupt.clear()

        # Cache instantâneo (0 ms) para frases curtas repetidas.
        cached_wav = self._cache_path_for(cleaned, instruct)
        if cached_wav is not None and cached_wav.is_file():
            self._player(cached_wav, self._interrupt)
            return TTSResult(spoken=True, text=cleaned, backend="qwen3")

        if not self.is_available():
            return self._fallback_speak(cleaned, "Ambiente .venv-tts não encontrado.")

        parts = _first_chunk_parts(cleaned) or [cleaned]

        try:
            worker = self._get_worker()
        except Exception as exc:
            return self._fallback_speak(cleaned, str(exc))

        temp_dir = Path(tempfile.gettempdir()) / f"panda_qwen3_{uuid.uuid4().hex[:8]}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        audio_queue: queue.Queue[Path | BaseException | None] = queue.Queue(maxsize=2)
        produced_files: list[Path] = []
        stop_producer = threading.Event()
        is_single_cacheable = cached_wav is not None and len(parts) == 1

        def _produce() -> None:
            try:
                for idx, chunk in enumerate(parts):
                    if self._interrupt.is_set() or stop_producer.is_set():
                        break
                    if is_single_cacheable and cached_wav is not None:
                        cached_wav.parent.mkdir(parents=True, exist_ok=True)
                        out_wav = cached_wav
                    else:
                        out_wav = temp_dir / f"part_{idx:03d}.wav"
                    wav_path = worker.synthesize(chunk, instruct, out_wav)
                    if not is_single_cacheable:
                        produced_files.append(wav_path)
                    if self._interrupt.is_set() or stop_producer.is_set():
                        break
                    audio_queue.put(wav_path)
            except BaseException as exc:
                audio_queue.put(exc)
            finally:
                audio_queue.put(None)

        producer = threading.Thread(target=_produce, name="Qwen3TTS-producer", daemon=True)
        producer.start()

        played_any = False
        try:
            while True:
                if self._interrupt.is_set():
                    stop_producer.set()
                    return TTSResult(spoken=played_any, text=cleaned, backend="qwen3")
                item = audio_queue.get()
                if item is None:
                    break
                if isinstance(item, BaseException):
                    if played_any:
                        logger.warning("Qwen3-TTS falhou no meio do streaming: %s", item)
                        return TTSResult(spoken=True, text=cleaned, backend="qwen3")
                    return self._fallback_speak(cleaned, str(item))
                if self._interrupt.is_set():
                    stop_producer.set()
                    return TTSResult(spoken=played_any, text=cleaned, backend="qwen3")
                self._player(item, self._interrupt)
                played_any = True
            if is_single_cacheable:
                self._prune_cache()
            self._schedule_idle_unload()
            return TTSResult(spoken=played_any, text=cleaned, backend="qwen3")
        finally:
            stop_producer.set()
            producer.join(timeout=1.0)
            for wav in produced_files:
                try:
                    wav.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                temp_dir.rmdir()
            except OSError:
                pass


__all__ = [
    "DEFAULT_QWEN3_INSTRUCT",
    "DEFAULT_QWEN3_MODEL_ID",
    "FIRST_CHUNK_MAX_CHARS",
    "LIGHT_QWEN3_BASE_MODEL_ID",
    "MAX_CACHE_FILES",
    "MAX_CACHE_TEXT_CHARS",
    "Qwen3TTSEngine",
    "_first_chunk_parts",
    "resolve_qwen3_python",
]
