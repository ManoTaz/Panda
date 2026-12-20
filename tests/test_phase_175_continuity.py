"""Tests for Phase 1.75 — Natural Interaction and Contextual Continuity."""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from panda.ai.base import (
    CommandInterpreter,
    DirectReply,
    ExecuteActions,
    InterpretationContext,
)
from panda.ai.ollama_client import OllamaInterpreter
from panda.ai.prompts import build_system_prompt
from panda.audio.base import AudioResult
from panda.config import PandaConfig, load_effective_config
from panda.core.orchestrator import (
    AssistantState,
    FollowupCapture,
    PandaOrchestrator,
    PipelineResult,
    QuestionCapture,
    is_exact_farewell,
)
from panda.gui.avatar_art import draw_avatar
from panda.gui.floating_avatar import FloatingAvatarWidget
from panda.gui.main_window import MainWindow
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ToolCall
from panda.registry.security import ConfirmationGate
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)
from panda.stt.base import SpeechToTextEngine, TranscriptionResult
from panda.tts.base import NullTTSEngine


def _app() -> QApplication:
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return QApplication([])


class _ScriptedInterpreter(CommandInterpreter):
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[InterpretationContext] = []

    def interpret(self, ctx: InterpretationContext, tools):
        self.calls.append(ctx)
        if not self.responses:
            return DirectReply(message="Ok.")
        return self.responses.pop(0)


class _SpyCapture:
    supports_silence_timeout = True

    def __init__(self, audio: AudioResult | None = None, *, trigger_speech_start: bool = False):
        self.audio = audio if audio is not None else AudioResult.from_pcm(b"", sample_rate=16000)
        self.trigger_speech_start = trigger_speech_start
        self.cancel_event = None
        self.on_speech_start = None
        self.calls: list[dict] = []

    def capture_utterance(self, max_seconds=None, silence_timeout_s=None, start_timeout_s=None):
        self.calls.append(
            {
                "max_seconds": max_seconds,
                "silence_timeout_s": silence_timeout_s,
                "start_timeout_s": start_timeout_s,
            }
        )
        if self.trigger_speech_start and callable(self.on_speech_start):
            self.on_speech_start()
        return self.audio

    def start_capture(self):
        pass

    def stop_capture(self):
        return self.audio

    def list_input_devices(self):
        return []


class _FakeSTT(SpeechToTextEngine):
    def __init__(self, texts: list[str]):
        self.texts = list(texts)
        self.calls = 0

    def transcribe(self, audio: AudioResult) -> TranscriptionResult:
        self.calls += 1
        text = self.texts.pop(0) if self.texts else ""
        return TranscriptionResult(text=text, language="pt")


def _make_orchestrator(tmp_path: Path, interpreter: CommandInterpreter, capture=None, stt=None):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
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
        interpreter=interpreter,
        audio_capture=capture,
        stt_engine=stt,
        tts_engine=NullTTSEngine(),
    )
    return orch, db


def test_config_phase_175_defaults_and_reload(tmp_path: Path):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    assert cfg.followup_enabled is True
    assert cfg.followup_timeout_s == 5.0
    assert cfg.followup_question_timeout_s == 10.0
    assert cfg.proactivity_level == "equilibrada"
    assert cfg.farewell_ends_session is True
    assert cfg.followup_countdown_ring is True
    assert cfg.interrupt_by_avatar is True
    assert cfg.interrupt_by_hotkey is True

    db = DatabaseManager(cfg.db_path)
    db.initialize()
    repo = SettingsRepo(db)
    repo.set_many(
        {
            "followup_enabled": False,
            "followup_timeout_s": 7.5,
            "followup_question_timeout_s": 15.0,
            "proactivity_level": "proativa",
            "farewell_ends_session": False,
            "followup_countdown_ring": False,
            "interrupt_by_avatar": False,
            "interrupt_by_hotkey": False,
        }
    )
    reloaded = load_effective_config(cfg, repo)
    assert reloaded.followup_enabled is False
    assert reloaded.followup_timeout_s == 7.5
    assert reloaded.followup_question_timeout_s == 15.0
    assert reloaded.proactivity_level == "proativa"
    assert reloaded.farewell_ends_session is False
    assert reloaded.followup_countdown_ring is False
    assert reloaded.interrupt_by_avatar is False
    assert reloaded.interrupt_by_hotkey is False
    db.close()


def test_exact_farewell_matching_never_uses_substring():
    for phrase in (
        "é isso",
        "Era só isso!",
        "pode descansar",
        "Obrigado, Panda.",
        "valeu",
        "pode encerrar",
        "até mais",
        "não preciso de mais nada",
        "encerrar chamado",
        "Panda, obrigado",
    ):
        assert is_exact_farewell(phrase) is True, phrase

    for non_farewell in (
        "Valeu, agora aumenta o volume",
        "Obrigado mas toca rock",
        "é isso mesmo que eu quero pesquisar",
        "Beleza, vou voltar pro meu jogo, valeu",
        "aumenta o volume",
    ):
        assert is_exact_farewell(non_farewell) is False, non_farewell


def test_farewell_shortcut_skips_ollama_and_long_farewell_uses_ai(tmp_path: Path):
    interp = _ScriptedInterpreter([
        DirectReply(message="Certo, aumentando."),
        DirectReply(message="Bom jogo! Qualquer coisa me chama.", end_session=True, expects_reply=False),
    ])
    orch, db = _make_orchestrator(tmp_path, interp)
    try:
        # Match exato: não chama Ollama
        r1 = orch.process_text("Obrigado, Panda!", source="voice", speak=False)
        assert r1.end_session is True
        assert r1.expects_reply is False
        assert len(interp.calls) == 0

        # Frase com despedida + comando: NÃO encerra, vai para IA
        r2 = orch.process_text("Valeu, agora aumenta o volume", source="voice", speak=False)
        assert r2.end_session is False
        assert len(interp.calls) == 1

        # Despedida longa via IA: end_session=True
        r3 = orch.process_text("Beleza, vou voltar pro meu jogo, valeu", source="voice", speak=False)
        assert r3.end_session is True
        assert r3.expects_reply is False
        assert len(interp.calls) == 2
    finally:
        db.close()


def test_ollama_parses_end_session_flag():
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": '{"kind":"reply","message":"Até mais!","end_session":true,"expects_reply":false}'
                }
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    interp = OllamaInterpreter(client=client)
    res = interp.interpret(InterpretationContext(user_text="vou voltar pro jogo, valeu"), [])
    assert isinstance(res, DirectReply)
    assert res.end_session is True
    assert res.expects_reply is False
    client.close()


def test_prompts_respect_proactivity_levels():
    p_disc = build_system_prompt(InterpretationContext(user_text="oi", proactivity_level="discreta"))
    p_eq = build_system_prompt(InterpretationContext(user_text="oi", proactivity_level="equilibrada"))
    p_pro = build_system_prompt(InterpretationContext(user_text="oi", proactivity_level="proativa"))
    assert "Proatividade discreta" in p_disc
    assert "Proatividade equilibrada" in p_eq
    assert "Proatividade alta" in p_pro
    assert "end_session" in p_eq


def test_followup_window_timeouts_and_speech_start_transition(tmp_path: Path):
    pcm = b"\x10\x00" * 1600
    states: list[AssistantState] = []

    capture = _SpyCapture(audio=AudioResult.from_pcm(pcm, sample_rate=16000), trigger_speech_start=True)
    stt = _FakeSTT(["aumenta o volume", "toca rock"])
    interp = _ScriptedInterpreter([
        DirectReply(message="Pronto."),
        DirectReply(message="Ok."),
    ])
    orch, db = _make_orchestrator(tmp_path, interp, capture=capture, stt=stt)
    orch.set_state_listener(states.append)
    try:
        # Normal FollowupCapture -> 5s timeout + AWAITING_FOLLOWUP -> LISTENING
        orch.process_voice_once(speak=False, followup=FollowupCapture())
        assert capture.calls[-1]["start_timeout_s"] == 5.0
        assert AssistantState.AWAITING_FOLLOWUP in states
        idx_follow = states.index(AssistantState.AWAITING_FOLLOWUP)
        assert AssistantState.LISTENING in states[idx_follow + 1 :]

        # QuestionCapture -> 10s timeout
        states.clear()
        orch.process_voice_once(speak=False, followup=QuestionCapture())
        assert capture.calls[-1]["start_timeout_s"] == 10.0
        assert AssistantState.AWAITING_FOLLOWUP in states
    finally:
        db.close()


def test_followup_silence_returns_idle_without_stt(tmp_path: Path):
    capture = _SpyCapture(audio=AudioResult.from_pcm(b"", sample_rate=16000))
    stt = _FakeSTT(["nao deve chamar"])
    interp = _ScriptedInterpreter([])
    orch, db = _make_orchestrator(tmp_path, interp, capture=capture, stt=stt)
    try:
        res = orch.process_voice_once(speak=False, followup=FollowupCapture())
        assert res.status == "silence"
        assert res.state == AssistantState.IDLE
        assert stt.calls == 0
    finally:
        db.close()


def test_avatar_awaiting_followup_and_countdown_ring():
    _app()
    avatar = FloatingAvatarWidget()
    avatar.set_countdown_enabled(True)
    avatar.set_state(AssistantState.AWAITING_FOLLOWUP)
    avatar.start_countdown(5.0)
    frac = avatar.countdown_fraction()
    assert frac is not None and 0.0 < frac <= 1.0
    assert "Aguardando complemento" in avatar.toolTip()

    # Garante que todos os estados (incluindo VISION, RESEARCH e AWAITING_FOLLOWUP) renderizam sem erro
    img = QImage(88, 88, QImage.Format.Format_ARGB32)
    painter = QPainter(img)
    for st in AssistantState:
        draw_avatar(painter, st, 0.5, 0.3, False, countdown=0.6 if st == AssistantState.AWAITING_FOLLOWUP else None)
    painter.end()

    # Transição para LISTENING limpa a contagem regressiva
    avatar.set_state(AssistantState.LISTENING)
    assert avatar.countdown_fraction() is None
    avatar.close()


def test_main_window_followup_wake_word_and_manual_interrupt(tmp_path: Path):
    _app()
    interp = _ScriptedInterpreter([DirectReply(message="Feito.")])
    orch, db = _make_orchestrator(tmp_path, interp)
    avatar = FloatingAvatarWidget()
    window = MainWindow(orch, floating_avatar=avatar, minimize_to_tray=False)
    try:
        paused_calls: list[bool] = []
        window.wake_listener.set_paused = lambda p: paused_calls.append(bool(p))  # type: ignore[method-assign]

        # 1. Resposta normal de voz agenda escuta complementar e mantém wake_word pausado
        res = PipelineResult(
            state=AssistantState.IDLE,
            status="reply",
            transcript="pausa a musica",
            message="Música pausada.",
        )
        window._on_pipeline_result(res)
        assert window._followup_request is res
        window._sync_conversation()
        assert paused_calls[-1] is True

        # 2. Clique no avatar durante espera complementar encerra o chamado e volta a IDLE
        window.handle_avatar_click()
        assert window._followup_request is None
        assert window._followup_capture is None

        # 3. Atalho global durante AWAITING_FOLLOWUP cancela contagem e inicia escuta
        window._followup_request = res
        window.trigger_voice_command = MagicMock()  # type: ignore[method-assign]
        window.handle_hotkey_pressed()
        assert window._followup_request is None
        window.trigger_voice_command.assert_called_once()

        # 4. Atalho global durante fala (busy) interrompe fala e agenda nova escuta
        window.worker.is_busy = lambda: True  # type: ignore[method-assign]
        window._interrupt_speech = MagicMock()  # type: ignore[method-assign]
        window._restart_voice_after_interrupt = False
        window.handle_hotkey_pressed()
        window._interrupt_speech.assert_called_once()
        assert window._restart_voice_after_interrupt is True

        # 4b. Clique no avatar durante fala (busy) também interrompe e agenda nova escuta
        window._interrupt_speech.reset_mock()
        window._restart_voice_after_interrupt = False
        window.handle_avatar_click()
        window._interrupt_speech.assert_called_once()
        assert window._restart_voice_after_interrupt is True

        # 5. Despedida (end_session=True) NÃO agenda escuta complementar
        window.worker.is_busy = lambda: False  # type: ignore[method-assign]
        window._followup_request = None
        farewell = PipelineResult(
            state=AssistantState.IDLE,
            status="reply",
            transcript="valeu",
            message="Tá bom, qualquer coisa me chama!",
            end_session=True,
        )
        window._on_pipeline_result(farewell)
        assert window._followup_request is None
    finally:
        window.force_quit = True
        window.shutdown()
        db.close()
