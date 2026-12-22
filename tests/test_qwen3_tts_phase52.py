"""Testes unitários da Fase 5.2 — Qwen3TTSEngine (sem carregar o modelo real)."""

from __future__ import annotations

import threading
from pathlib import Path

from panda.config import PandaConfig
from panda.tts import Qwen3TTSEngine, create_tts_engine
from panda.tts.base import TextToSpeechEngine, TTSResult
from panda.tts.qwen3_tts import _first_chunk_parts


class _FakeFallbackTTS(TextToSpeechEngine):
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.interrupted = False

    def speak(self, text: str) -> TTSResult:
        self.spoken.append(text)
        return TTSResult(spoken=True, text=text, backend="fake_fallback")

    def interrupt(self) -> None:
        self.interrupted = True


class _FakeWorker:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str]] = []
        self.closed = False

    def synthesize(self, text: str, instruct: str, out_wav: Path, **_kw) -> Path:
        if self.fail:
            raise RuntimeError("falha simulada no worker")
        self.calls.append((text, instruct))
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        out_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
        return out_wav

    def warmup(self, **_kw) -> dict:
        self.warmed = True
        return {"ok": True, "ready": True}

    def close(self) -> None:
        self.closed = True


def test_config_and_factory_return_qwen3_engine(tmp_path: Path):
    cfg = PandaConfig(
        data_dir=tmp_path,
        tts_backend="qwen3",
        qwen3_voice_instruct="Brazilian Portuguese cheerful voice",
        qwen3_python_path=tmp_path / "python.exe",
    )
    assert cfg.tts_backend == "qwen3"
    assert "Brazilian" in cfg.qwen3_voice_instruct
    engine = create_tts_engine(cfg)
    assert isinstance(engine, Qwen3TTSEngine)
    engine.close()


def test_streaming_sentence_queue_and_interrupt():
    worker = _FakeWorker()
    played: list[Path] = []
    engine = Qwen3TTSEngine(
        worker_client=worker,
        voice_instruct="cheerful Brazilian",
        player=lambda path, _ev: played.append(path),
    )
    res = engine.speak("Primeira frase pronta. Segunda frase também! Terceira frase final.")
    assert res.spoken is True
    assert len(worker.calls) >= 2
    assert len(played) == len(worker.calls)

    # Interrupt durante a reprodução impede frases seguintes.
    played_interrupt: list[Path] = []

    def _play_and_interrupt(path: Path, ev: threading.Event) -> None:
        played_interrupt.append(path)
        engine.interrupt()
        assert ev.is_set() is True

    engine._player = _play_and_interrupt
    worker.calls.clear()
    engine.speak("Frase um. Frase dois. Frase três. Frase quatro.")
    assert len(played_interrupt) == 1

    engine.close()
    assert worker.closed is True


def test_fallback_when_worker_fails_or_unavailable():
    fb = _FakeFallbackTTS()
    engine_fail = Qwen3TTSEngine(
        worker_client=_FakeWorker(fail=True),
        fallback_engine=fb,
        player=lambda _p, _ev: None,
    )
    res = engine_fail.speak("Oi, tudo bem?")
    assert res.spoken is True
    assert res.backend == "fake_fallback"
    assert fb.spoken == ["Oi, tudo bem?"]
    engine_fail.close()

    fb2 = _FakeFallbackTTS()
    engine_unavail = Qwen3TTSEngine(
        python_path=Path("C:/nao/existe/python.exe"),
        fallback_engine=fb2,
        player=lambda _p, _ev: None,
    )
    # Sem worker e sem python válido -> fallback imediato.
    engine_unavail.python_path = None
    res2 = engine_unavail.speak("Sem worker")
    assert res2.spoken is True and fb2.spoken == ["Sem worker"]
    engine_unavail.close()


def test_short_phrase_cache_avoids_second_synthesize(tmp_path: Path):
    worker = _FakeWorker()
    played: list[Path] = []
    engine = Qwen3TTSEngine(
        worker_client=worker,
        data_dir=tmp_path,
        cache_enabled=True,
        player=lambda p, _ev: played.append(p),
    )

    r1 = engine.speak("Prontinho!")
    assert r1.spoken is True
    assert len(worker.calls) == 1
    assert len(played) == 1

    # 2ª chamada toca direto do cache WAV (0 ms, sem chamar o worker).
    r2 = engine.speak("Prontinho!")
    assert r2.spoken is True
    assert len(worker.calls) == 1
    assert len(played) == 2
    engine.close()


def test_first_chunk_parts_and_config_fields(tmp_path: Path):
    long_first = (
        "Oi, tudo bem por aí, eu já preparei o seu resumo completo e agora vou mostrar tudo na tela."
    )
    chunks = _first_chunk_parts(long_first, max_first_chars=55)
    assert len(chunks) >= 2
    assert len(chunks[0]) <= 70

    cfg = PandaConfig(
        data_dir=tmp_path,
        tts_backend="qwen3",
        qwen3_model_id="Qwen/Qwen3-TTS-12Hz-0.6B-Base",
        qwen3_ref_audio=tmp_path / "voz.wav",
        qwen3_ref_text="Oi, essa é a minha voz de teste.",
        qwen3_cache_enabled=True,
    )
    assert cfg.qwen3_ref_audio == tmp_path / "voz.wav"
    assert cfg.qwen3_ref_text == "Oi, essa é a minha voz de teste."
    assert cfg.qwen3_cache_enabled is True
