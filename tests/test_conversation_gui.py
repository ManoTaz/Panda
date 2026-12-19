"""Headless conversation controls with no microphone or model invocation."""

import os
import threading
import time
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from panda.__main__ import build_orchestrator
from panda.ai.base import DirectReply
from panda.audio.base import AudioResult
from panda.core.orchestrator import AssistantState, PipelineResult
from panda.gui.floating_avatar import FloatingAvatarWidget
from panda.gui.main_window import MainWindow
from panda.stt.faster_whisper_stt import MockSTTEngine


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    orch, db = build_orchestrator(data_dir=tmp_path)
    orch.audio_capture = Mock()
    orch.stt_engine = MockSTTEngine()
    orch.set_silent_mode(True)
    win = MainWindow(orch, floating_avatar=FloatingAvatarWidget(), minimize_to_tray=False)
    try:
        yield win
    finally:
        win.shutdown()
        win.close()
        app.processEvents()
        db.close()


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    assert predicate()


def test_conversation_controls_and_timeout(window, monkeypatch):
    orch = window.orchestrator
    view = window.status_view
    avatar = window.floating_avatar
    interrupt = Mock()
    monkeypatch.setattr(orch, "interrupt_speech", interrupt)
    view.conversation_button.click()
    assert orch.conversation_active and window._next_turn.isActive()
    assert window.wake_listener._paused and "Conversa ativa" in avatar.toolTip()
    view.set_state(AssistantState.RESPONDING)
    view.interrupt_button.click()
    interrupt.assert_called_once()
    window.wake_listener.wake_word_detected.emit()
    window.wake_listener.command_detected.emit("ignorar")
    assert not window.worker.is_busy()
    avatar._action_conversation.trigger()
    assert not orch.conversation_active and not window._next_turn.isActive()
    assert not window.wake_listener._paused
    window.conversation_shortcut.activated.emit()
    assert orch.conversation_active

    def expire():
        orch.stop_conversation()
        return True

    monkeypatch.setattr(orch, "expire_conversation", expire)
    window._listen_next_turn()
    assert not window._next_turn.isActive() and not window.wake_listener._paused
    orch.audio_capture.capture_utterance.assert_not_called()


def test_next_turn_waits_for_completion_and_stops_on_error(window, monkeypatch):
    orch = window.orchestrator
    release = threading.Event()
    entered = threading.Event()
    calls = []

    def process(speak):
        calls.append(speak)
        entered.set()
        assert release.wait(2)
        return PipelineResult(
            state=AssistantState.IDLE, status="execution_error", message="teste",
            transcript="ação recusada" if len(calls) == 1 else None,
        )

    monkeypatch.setattr(orch, "process_voice_once", process)
    window.toggle_conversation()
    try:
        wait_for(entered.is_set)
        assert not window._next_turn.isActive()
        window._listen_next_turn()
        assert len(calls) == 1 and window.wake_listener._paused
    finally:
        release.set()
    wait_for(lambda: not orch.conversation_active and not window.worker.is_busy())
    assert len(calls) == 2 and not window._next_turn.isActive()


def test_queued_turn_discarded_after_stop(window):
    window.toggle_conversation()
    window.toggle_conversation()
    assert window.worker.submit_voice(conversation=True)
    wait_for(lambda: not window.worker.is_busy())
    window.orchestrator.audio_capture.capture_utterance.assert_not_called()


def test_stop_during_capture_discards_audio(window):
    orch = window.orchestrator
    entered = threading.Event()
    cancelled = threading.Event()

    def capture(**kwargs):
        entered.set()
        if orch.audio_capture.cancel_event.wait(2):
            cancelled.set()
        return AudioResult()

    orch.audio_capture.capture_utterance.side_effect = capture
    orch.stt_engine = Mock()
    window.toggle_conversation()
    wait_for(entered.is_set)
    window.status_view.conversation_button.click()
    wait_for(lambda: not window.worker.is_busy() and not window.wake_listener._paused)
    assert cancelled.is_set() and not window._next_turn.isActive()
    orch.stt_engine.transcribe.assert_not_called()


def test_temporary_reply_silence_and_timeout(window):
    orch = window.orchestrator
    orch.audio_capture.capture_utterance.return_value = AudioResult()
    orch.stt_engine = MockSTTEngine(["Olá", ""])
    orch.interpreter = Mock()
    orch.interpreter.interpret.return_value = DirectReply(message="Oi!")
    results = []
    window.worker.result_ready.connect(results.append)
    window.toggle_conversation()
    wait_for(lambda: len(results) == 2 and window._next_turn.isActive())
    assert [result.status for result in results] == ["reply", "silence"]
    assert window.status_view.response_display.toPlainText() == "Oi!"
    orch._last_activity -= orch.config.conversation_timeout_s + 1
    wait_for(lambda: not orch.conversation_active)
    assert not window.wake_listener._paused and not window._next_turn.isActive()
    window.history_view.refresh()
    assert window.history_view.table.rowCount() == 0


def test_typed_turn_preempts_listening(window):
    orch = window.orchestrator
    orch.interpreter = Mock()
    orch.interpreter.interpret.return_value = DirectReply(message="Recebi")
    def listen(**_):
        orch.audio_capture.cancel_event.wait(2)
        return AudioResult()
    orch.audio_capture.capture_utterance.side_effect = listen
    window.toggle_conversation()
    view = window.status_view
    wait_for(lambda: orch.state == AssistantState.LISTENING and view.send_button.isEnabled())
    view.command_input.setText("Olá")
    view.send_button.click()
    wait_for(lambda: view.response_display.toPlainText() == "Recebi")
    assert orch.interpreter.interpret.call_args.args[0].user_text == "Olá"
    window.toggle_conversation()


def test_conversation_settings_round_trip(window, tmp_path):
    view = window.voice_ai_settings_view
    assert view.conversation_temporary.isChecked()
    view.conversation_temporary.setChecked(False)
    view.conversation_timeout.setValue(90)
    view.conversation_roots.setPlainText("relative")
    assert not view.save_settings()
    view.conversation_roots.setPlainText(str(tmp_path))
    assert view.save_settings()
    cfg = window.orchestrator.config
    assert cfg.conversation_timeout_s == 90 and not cfg.conversation_temporary
    assert cfg.conversation_roots == [tmp_path]
    view.conversation_roots.clear()
    view.load_from_config()
    assert view.conversation_roots.toPlainText() == str(tmp_path)
