"""Piper local neural TTS engine (subprocess CLI / module + WAV playback)."""

from __future__ import annotations

import threading

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from collections.abc import Callable
from pathlib import Path

from panda.tts.base import TTSResult, TTSUnavailableError, TextToSpeechEngine


def _measure_wav_duration_ms(wav_path: Path) -> int:
    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate() or 1
            return int((frames / rate) * 1000)
    except Exception:
        return 0


def _play_wav_file(wav_path: Path, interrupt: threading.Event | None = None) -> None:
    """Play a WAV file synchronously via winsound or pygame.mixer."""
    try:
        import winsound

        if interrupt is None:
            winsound.PlaySound(str(wav_path), winsound.SND_FILENAME)
        else:
            duration = _measure_wav_duration_ms(wav_path) / 1000
            winsound.PlaySound(str(wav_path), winsound.SND_FILENAME | winsound.SND_ASYNC)
            if interrupt.wait(duration + 0.1):
                winsound.PlaySound(None, 0)
        return
    except Exception:
        pass

    try:
        import pygame  # type: ignore[import-not-found]

        if not pygame.mixer.get_init():
            pygame.mixer.init()
        sound = pygame.mixer.Sound(str(wav_path))
        channel = sound.play()
        while channel is not None and channel.get_busy():
            if interrupt is not None and interrupt.is_set():
                channel.stop()
                break
            time.sleep(0.05)
        return
    except Exception as exc:
        raise TTSUnavailableError(f"Falha ao reproduzir áudio WAV do Piper: {exc}") from exc


class PiperTTSEngine(TextToSpeechEngine):
    """Text-to-Speech engine using local Piper binary or Python `piper` module."""

    def __init__(
        self,
        executable: Path | str | None = None,
        voice_model: Path | str | None = None,
        player: Callable[[Path], None] | None = None,
        timeout_s: float = 30.0,
        data_dir: Path | None = None,
    ) -> None:
        self._interrupt = threading.Event()
        self.executable = Path(executable) if executable is not None else None
        self.voice_model = Path(voice_model) if voice_model is not None else None
        self._player = player or _play_wav_file
        self.timeout_s = timeout_s
        self.data_dir = data_dir

    def _resolve_command(self, output_wav: Path) -> list[str]:
        if self.voice_model is None or not self.voice_model.exists():
            raise TTSUnavailableError(
                "Modelo de voz Piper (.onnx) não configurado ou não encontrado."
            )

        exe_path: str | None = None
        if self.executable is not None:
            if not self.executable.exists():
                raise TTSUnavailableError(
                    f"Executável Piper não encontrado em: {self.executable}"
                )
            exe_path = str(self.executable)
        else:
            found = shutil.which("piper") or shutil.which("piper.exe")
            if found:
                exe_path = found

        if exe_path is not None:
            return [
                exe_path,
                "--model",
                str(self.voice_model),
                "--output_file",
                str(output_wav),
            ]

        if importlib.util.find_spec("piper") is not None:
            return [
                sys.executable,
                "-m",
                "piper",
                "--model",
                str(self.voice_model),
                "--output_file",
                str(output_wav),
            ]

        raise TTSUnavailableError(
            "Piper não encontrado (nem executável 'piper.exe' nem módulo Python 'piper')."
        )

    def is_available(self) -> bool:
        if self.voice_model is None or not self.voice_model.exists():
            return False
        if self.executable is not None:
            return self.executable.exists()
        if shutil.which("piper") or shutil.which("piper.exe"):
            return True
        return importlib.util.find_spec("piper") is not None

    def interrupt(self) -> None:
        self._interrupt.set()

    def speak(self, text: str) -> TTSResult:
        self._interrupt.clear()
        clean_text = text.strip()
        if not clean_text:
            return TTSResult(spoken=False, backend="piper", text=text, duration_ms=0)

        tmp_file = tempfile.NamedTemporaryFile(dir=self.data_dir, suffix=".wav", delete=False)
        wav_path = Path(tmp_file.name)
        tmp_file.close()

        try:
            cmd = self._resolve_command(wav_path)
            proc = subprocess.run(
                cmd,
                input=clean_text.encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                timeout=self.timeout_s,
                check=False,
            )
            if proc.returncode != 0:
                stderr_msg = proc.stderr.decode("utf-8", errors="replace").strip()
                raise TTSUnavailableError(
                    f"Piper retornou código {proc.returncode}: {stderr_msg or 'erro desconhecido'}"
                )
            if not wav_path.exists() or wav_path.stat().st_size == 0:
                raise TTSUnavailableError("Piper não gerou arquivo WAV de saída.")

            duration_ms = _measure_wav_duration_ms(wav_path)
            if not self._interrupt.is_set():
                if self._player is _play_wav_file:
                    _play_wav_file(wav_path, self._interrupt)
                else:
                    self._player(wav_path)
            return TTSResult(
                spoken=True,
                backend="piper",
                text=clean_text,
                duration_ms=duration_ms,
            )
        except TTSUnavailableError:
            raise
        except Exception as exc:
            raise TTSUnavailableError(f"Erro ao sintetizar fala com Piper: {exc}") from exc
        finally:
            try:
                if wav_path.exists():
                    wav_path.unlink()
            except OSError:
                pass
