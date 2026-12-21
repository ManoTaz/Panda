"""Testes unitários da Fase 5.1 — Avatar Vivo."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time
from types import SimpleNamespace

import pytest
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from panda.actions.core_actions import register_core_actions
from panda.ai.base import DirectReply
from panda.ai.ollama_client import OllamaInterpreter
from panda.ai.tool_catalog import select_tools
from panda.core.orchestrator import AssistantState
from panda.gui.avatar_art import VALID_EMOTIONS, draw_avatar
from panda.gui.floating_avatar import (
    _HWND_TOPMOST,
    _SWP_NOACTIVATE,
    FloatingAvatarWidget,
    _enforce_topmost,
)
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies


@pytest.fixture
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_enforce_topmost_calls_set_window_pos_with_noactivate(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
):
    calls: list[tuple] = []

    class _FakeUser32:
        def SetWindowPos(self, *args):
            calls.append(args)
            return 1

    monkeypatch.setattr("panda.gui.floating_avatar.sys.platform", "win32")
    monkeypatch.setattr(
        "panda.gui.floating_avatar.ctypes.windll",
        SimpleNamespace(user32=_FakeUser32()),
        raising=False,
    )
    widget = FloatingAvatarWidget()
    assert _enforce_topmost(widget) is True
    assert len(calls) == 1
    assert calls[0][1] == _HWND_TOPMOST
    assert (calls[0][6] & _SWP_NOACTIVATE) == _SWP_NOACTIVATE


def test_pause_motion_expiration_and_resume(qapp: QApplication):
    avatar = FloatingAvatarWidget()
    assert avatar.is_motion_paused() is False

    avatar.pause_motion(60)
    assert avatar.is_motion_paused() is True
    assert "Voltar" in avatar._action_pause_motion.text()

    avatar.resume_motion()
    assert avatar.is_motion_paused() is False
    assert "parada" in avatar._action_pause_motion.text().casefold()

    # Expiração automática
    avatar._motion_paused_until = time.monotonic() - 1.0
    assert avatar.is_motion_paused() is False


def test_draw_avatar_renders_all_six_emotions_without_error(qapp: QApplication):
    assert VALID_EMOTIONS == {"neutral", "proud", "curious", "shy", "worried", "excited"}
    for emotion in VALID_EMOTIONS:
        img = QImage(88, 88, QImage.Format.Format_ARGB32)
        with QPainter(img) as p:
            draw_avatar(
                p,
                AssistantState.RESPONDING,
                1.2,
                0.3,
                False,
                emotion=emotion,
                float_dy=1.5,
            )


def test_ollama_parse_emotion_with_neutral_fallback():
    r_ok = OllamaInterpreter._interpret_structured_dict(
        {"kind": "reply", "message": "Pronto!", "emotion": "proud"},
        '{"kind": "reply", "message": "Pronto!", "emotion": "proud"}',
    )
    assert isinstance(r_ok, DirectReply)
    assert r_ok.emotion == "proud"

    r_bad = OllamaInterpreter._interpret_structured_dict(
        {"kind": "reply", "message": "Oi", "emotion": "raiva_invalida"},
        '{"kind": "reply", "message": "Oi", "emotion": "raiva_invalida"}',
    )
    assert isinstance(r_bad, DirectReply)
    assert r_bad.emotion == "neutral"

    r_missing = OllamaInterpreter._interpret_structured_dict(
        {"kind": "reply", "message": "Oi"},
        '{"kind": "reply", "message": "Oi"}',
    )
    assert isinstance(r_missing, DirectReply)
    assert r_missing.emotion == "neutral"


def test_avatar_actions_registered_and_in_tool_catalog():
    reg = FunctionRegistry()
    deps = ActionDependencies(
        config=None,  # type: ignore[arg-type]
        db=None,  # type: ignore[arg-type]
        settings_repo=None,  # type: ignore[arg-type]
        apps_repo=None,  # type: ignore[arg-type]
        sites_repo=None,  # type: ignore[arg-type]
        routines_repo=None,  # type: ignore[arg-type]
        history_repo=None,  # type: ignore[arg-type]
        registry=reg,
        confirmation_gate=None,  # type: ignore[arg-type]
    )
    register_core_actions(reg, deps)
    for name in ("move_avatar", "pause_avatar_motion", "resume_avatar_motion"):
        assert name in reg
        assert reg.get(name).requires_confirmation is False

    tools = [{"function": {"name": s.name}} for s in reg.list_specs()] + [
        {"function": {"name": "change_volume"}},
    ]
    sel_move = {t["function"]["name"] for t in select_tools("sai da frente", tools)}
    assert "move_avatar" in sel_move
    sel_pause = {t["function"]["name"] for t in select_tools("fica quietinha por uma hora", tools)}
    assert "pause_avatar_motion" in sel_pause
    sel_vol = {t["function"]["name"] for t in select_tools("aumenta o volume", tools)}
    assert "move_avatar" not in sel_vol
