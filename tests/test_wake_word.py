"""Tests for wake-word parsing, command extraction, and GUI switch/mute integration."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from panda.__main__ import build_orchestrator
from panda.audio.wake_word import extract_wake_command, parse_wake_words
from panda.gui.floating_avatar import FloatingAvatarWidget
from panda.gui.main_window import MainWindow
from panda.gui.tray import PandaTrayIcon
from panda.tts import NullTTSEngine


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def test_parse_wake_words_and_extract_command() -> None:
    words = parse_wake_words("Panda, Ei Panda, OK Panda, panda")
    assert words == ["panda", "ei panda", "ok panda"]

    matched, rem = extract_wake_command("Ei Panda, que horas são?", words)
    assert matched is True
    assert rem == "que horas são?"

    matched2, rem2 = extract_wake_command("Panda!", words)
    assert matched2 is True
    assert rem2 == ""

    matched3, rem3 = extract_wake_command("Abrir o navegador por favor", words)
    assert matched3 is False
    assert rem3 == ""


def test_wake_word_switch_and_mute_hotkey_sync_gui(tmp_path: Path) -> None:
    _ensure_qapp()
    orch, db = build_orchestrator(data_dir=tmp_path)
    orch.tts_engine = NullTTSEngine()
    avatar = FloatingAvatarWidget()
    tray = PandaTrayIcon(orch)
    win = MainWindow(
        orch,
        tray_icon=tray,
        floating_avatar=avatar,
        minimize_to_tray=False,
    )

    try:
        # Initially disabled
        assert win.status_view.wake_word_checkbox.isChecked() is False
        assert tray.action_wake_word.isChecked() is False
        assert avatar._action_wake_word.isChecked() is False

        # Enable via StatusView switch (prevent actual thread start in headless test)
        win.wake_listener.start = lambda: None  # type: ignore[method-assign]
        win.status_view.wake_word_checkbox.setChecked(True)
        assert orch.config.wake_word_enabled is True
        assert tray.action_wake_word.isChecked() is True
        assert avatar._action_wake_word.isChecked() is True
        assert win.wake_listener.is_enabled() is True

        # Toggle mute via toggle_wake_word()
        win.toggle_wake_word()
        assert orch.config.wake_word_enabled is False
        assert win.status_view.wake_word_checkbox.isChecked() is False
        assert tray.action_wake_word.isChecked() is False
        assert avatar._action_wake_word.isChecked() is False
        assert win.wake_listener.is_enabled() is False

        # Save mute hotkey & wake words in VoiceAISettingsView
        view = win.voice_ai_settings_view
        view.mute_hotkey_input.setText("Ctrl+Shift+M")
        view.wake_words_input.setText("panda, ei assistente")
        view.wake_word_model_combo.setCurrentText("base")
        assert view.save_settings() is True
        assert orch.config.mute_hotkey == "Ctrl+Shift+M"
        assert orch.config.wake_words == "panda, ei assistente"
        assert orch.config.wake_word_whisper_model == "base"
    finally:
        win.force_quit = True
        win.shutdown()
        win.close()
        db.close()
        QApplication.processEvents()


def test_quiet_wake_phrase_and_long_command():
    from panda.audio.wake_word import _SpeechWindow

    window = _SpeechWindow(200)
    quiet = bytes(2560)
    voice = b"\x60\x00" * 1280
    for block in [quiet] * 12 + [voice] * 6 + [quiet] * 6 + [voice] * 38 + [quiet] * 8:
        assert window.feed(block) is None
    assert window.feed(quiet).count(voice) == 44
