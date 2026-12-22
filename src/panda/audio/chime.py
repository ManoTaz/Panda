"""Efeito sonoro leve sintetizado em memória ao abrir o microfone.

Zero arquivos externos, zero gravação em disco e não bloqueia a captura de áudio.
"""

from __future__ import annotations

import io
import logging
import math
import struct
import sys
import threading
import wave
from typing import Callable

logger = logging.getLogger("panda.audio.chime")

_SAMPLE_RATE = 24000
_CACHED_WAV: bytes | None = None


def build_listen_chime_wav() -> bytes:
    """Gera um chime curto e suave (duas notas ascendentes, ~260 ms) em WAV PCM16."""
    global _CACHED_WAV
    if _CACHED_WAV is not None:
        return _CACHED_WAV

    notes = (
        (659.25, 0.110, 0.34),  # E5
        (880.00, 0.150, 0.38),  # A5
    )
    # Give Bluetooth output time to wake before the first audible sample.
    samples: list[int] = [0] * int(_SAMPLE_RATE * 0.16)
    for freq, dur_s, amp in notes:
        total = int(_SAMPLE_RATE * dur_s)
        attack = max(1, int(_SAMPLE_RATE * 0.008))
        release = max(1, int(_SAMPLE_RATE * 0.035))
        for i in range(total):
            if i < attack:
                env = i / attack
            elif i >= total - release:
                env = max(0.0, (total - i) / release)
            else:
                env = 1.0
            val = math.sin(2.0 * math.pi * freq * (i / _SAMPLE_RATE)) * amp * env
            samples.append(max(-32767, min(32767, int(val * 32767.0))))

    samples.extend([0] * int(_SAMPLE_RATE * 0.06))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(_SAMPLE_RATE)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))

    _CACHED_WAV = buf.getvalue()
    return _CACHED_WAV


def _default_win_play(wav_bytes: bytes) -> None:
    """Reproduz o WAV em memória em uma thread daemon (Python não aceita SND_MEMORY | SND_ASYNC)."""
    if sys.platform != "win32":
        return

    def _run() -> None:
        try:
            import winsound

            winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)
        except Exception as exc:
            logger.warning("Falha ao reproduzir chime de escuta: %s", exc)

    threading.Thread(target=_run, name="panda-listen-chime", daemon=True).start()


def play_listen_chime(
    *,
    enabled: bool = True,
    silent_mode: bool = False,
    player: Callable[[bytes], None] | None = None,
) -> bool:
    """Reproduz o som de abertura do microfone de forma assíncrona e segura."""
    if not enabled or silent_mode:
        return False
    try:
        wav_bytes = build_listen_chime_wav()
        (player or _default_win_play)(wav_bytes)
        return True
    except Exception as exc:
        logger.warning("Falha ao iniciar chime de escuta: %s", exc)
        return False


__all__ = ["build_listen_chime_wav", "play_listen_chime"]
