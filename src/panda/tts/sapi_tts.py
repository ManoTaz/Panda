"""Windows SAPI.SpVoice TTS fallback engine with graceful COM error handling."""

from __future__ import annotations

import time
from typing import Any

from panda.tts.base import TTSResult, TTSUnavailableError, TextToSpeechEngine


class WindowsSapiTTSEngine(TextToSpeechEngine):
    """Text-to-Speech engine using Windows COM `SAPI.SpVoice`."""

    def __init__(self, rate: int = 0, volume: int = 100) -> None:
        self.rate = rate
        self.volume = volume

    @staticmethod
    def _create_voice() -> tuple[Any, bool]:
        try:
            import win32com.client  # type: ignore[import-not-found]
        except Exception as exc:
            raise TTSUnavailableError(
                "pywin32 (win32com.client) não está disponível para SAPI."
            ) from exc

        coinitialized = False
        try:
            import pythoncom  # type: ignore[import-not-found]

            pythoncom.CoInitialize()
            coinitialized = True
        except Exception:
            coinitialized = False

        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            return voice, coinitialized
        except Exception as exc:
            if coinitialized:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    pass
            raise TTSUnavailableError(f"Falha ao inicializar SAPI.SpVoice: {exc}") from exc

    @classmethod
    def is_available(cls) -> bool:
        try:
            _voice, coinitialized = cls._create_voice()
        except TTSUnavailableError:
            return False
        except Exception:
            return False
        if coinitialized:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass
        return True

    def speak(self, text: str) -> TTSResult:
        clean_text = text.strip()
        if not clean_text:
            return TTSResult(spoken=False, backend="sapi", text=text, duration_ms=0)

        start = time.monotonic()
        voice, coinitialized = self._create_voice()
        try:
            try:
                voice.Rate = self.rate
                voice.Volume = max(0, min(100, self.volume))
            except Exception:
                pass
            voice.Speak(clean_text)
        except Exception as exc:
            raise TTSUnavailableError(f"Erro COM ao falar via SAPI.SpVoice: {exc}") from exc
        finally:
            if coinitialized:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    pass

        elapsed_ms = int((time.monotonic() - start) * 1000)
        return TTSResult(
            spoken=True,
            backend="sapi",
            text=clean_text,
            duration_ms=elapsed_ms,
        )
