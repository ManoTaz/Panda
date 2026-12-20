"""Tests for Whisper anti-hallucination filter and fast-exit for noise."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from panda.ai.base import CommandInterpreter, DirectReply, InterpretationContext
from panda.ai.prompts import build_system_prompt
from panda.audio.base import AudioResult
from panda.config import PandaConfig
from panda.core.orchestrator import AssistantState, PandaOrchestrator, is_noise_only
from panda.registry.registry import FunctionRegistry
from panda.registry.security import ConfirmationGate
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.stt.faster_whisper_stt import (
    DEFAULT_WHISPER_INITIAL_PROMPT,
    FasterWhisperSTT,
    MockSTTEngine,
    is_whisper_hallucination,
)
from panda.tts.base import NullTTSEngine


class _RecordingInterpreter(CommandInterpreter):
    def __init__(self) -> None:
        self.calls: list[InterpretationContext] = []

    def interpret(self, ctx: InterpretationContext, tools):
        self.calls.append(ctx)
        return DirectReply(message="ok")


def test_default_prompt_is_short_vocab_list():
    assert "comandos de voz em português" not in DEFAULT_WHISPER_INITIAL_PROMPT.casefold()
    assert "Panda" in DEFAULT_WHISPER_INITIAL_PROMPT
    assert len(DEFAULT_WHISPER_INITIAL_PROMPT) < 100


def test_is_whisper_hallucination_detects_prompt_and_classics():
    prompt = DEFAULT_WHISPER_INITIAL_PROMPT
    assert is_whisper_hallucination(prompt, prompt) is True
    assert is_whisper_hallucination("Panda, Spotify, YouTube, Chrome", prompt) is True
    assert is_whisper_hallucination(
        "Comandos de voz em português brasileiro para o assistente Panda.", prompt
    ) is True
    assert is_whisper_hallucination("Obrigado por assistir!", prompt) is True
    assert is_whisper_hallucination("Obrigada por assistir.", prompt) is True
    assert is_whisper_hallucination("Legendas pela comunidade", prompt) is True
    assert is_whisper_hallucination("Inscreva-se no canal!", prompt) is True
    assert is_whisper_hallucination("Inscreva-se", prompt) is True
    assert is_whisper_hallucination("amara.org", prompt) is True

    # Comandos reais não podem ser descartados
    assert is_whisper_hallucination("Panda, toca rock no Spotify", prompt) is False
    assert is_whisper_hallucination("aumenta o volume", prompt) is False
    assert is_whisper_hallucination("Que horas são?", prompt) is False


def test_faster_whisper_filters_no_speech_prob_and_hallucination():
    stt = FasterWhisperSTT(initial_prompt=DEFAULT_WHISPER_INITIAL_PROMPT)

    class _FakeModel:
        def __init__(self, segments):
            self._segments = segments

        def transcribe(self, source, **kwargs):
            return iter(self._segments), SimpleNamespace(language="pt", duration=1.0)

    audio = AudioResult.from_pcm(b"\x01\x00" * 1600, sample_rate=16000)

    # Segmento com no_speech_prob > 0.6 é ignorado
    stt._model = _FakeModel([
        SimpleNamespace(start=0.0, end=0.5, text="ruido", avg_logprob=-0.3, no_speech_prob=0.85),
        SimpleNamespace(start=0.5, end=1.0, text="aumenta o volume", avg_logprob=-0.2, no_speech_prob=0.2),
    ])
    res = stt.transcribe(audio)
    assert res.text == "aumenta o volume"

    # Alucinação clássica vira ""
    stt._model = _FakeModel([
        SimpleNamespace(start=0.0, end=1.0, text="Obrigado por assistir.", avg_logprob=-0.1, no_speech_prob=0.1),
    ])
    res2 = stt.transcribe(audio)
    assert res2.text == ""


def test_is_noise_only():
    for noise in ("", "...", "ã", "a", "hum", "humm", "ahn", "ah", "eh", "hm"):
        assert is_noise_only(noise) is True, noise

    for valid in ("oi", "sim", "não", "ok", "pausa", "toca rock", "que horas são"):
        assert is_noise_only(valid) is False, valid


def test_orchestrator_discards_noise_before_ollama(tmp_path: Path):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    interp = _RecordingInterpreter()
    orch = PandaOrchestrator(
        config=cfg,
        db=db,
        settings_repo=SettingsRepo(db),
        apps_repo=AppsRepo(db),
        sites_repo=SitesRepo(db),
        routines_repo=RoutinesRepo(db),
        history_repo=HistoryRepo(db),
        registry=FunctionRegistry(),
        confirmation_gate=ConfirmationGate(),
        interpreter=interp,
        stt_engine=MockSTTEngine(["hum"]),
        tts_engine=NullTTSEngine(),
    )
    try:
        for text in ("...", "hum", "ahn", "ã"):
            r = orch.process_text(text, source="voice", speak=False)
            assert r.status == "silence"
            assert r.state == AssistantState.IDLE
        assert len(interp.calls) == 0
    finally:
        db.close()


def test_prompt_contains_fast_fail_instruction():
    prompt = build_system_prompt(InterpretationContext(user_text="oi"))
    assert "ruído de transcrição" in prompt
    assert '"end_session":true' in prompt
