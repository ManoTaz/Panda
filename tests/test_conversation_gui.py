"""Headless conversation controls with no microphone or model invocation."""

import os
import threading
import time
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from panda.__main__ import build_orchestrator
from panda.ai.base import ClarificationRequired, DirectReply, ExecuteActions
from panda.registry.schema import ToolCall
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


def test_unheard_voice_retries_once_then_stops(window):
    orch = window.orchestrator
    orch.audio_capture.capture_utterance.return_value = AudioResult()
    orch.stt_engine = MockSTTEngine(["", ""])
    results = []
    window.worker.result_ready.connect(results.append)
    window.trigger_voice_command()
    wait_for(lambda: len(results) == 2 and not window.wake_listener._paused)
    assert results[0].retry_listening and results[1].status == "silence"
    assert not window._next_turn.isActive()
    assert orch.audio_capture.capture_utterance.call_args.kwargs["max_seconds"] <= 8


def test_wake_word_asks_then_listens_without_conversation(window):
    orch = window.orchestrator
    orch.audio_capture.capture_utterance.return_value = AudioResult()
    orch.stt_engine = MockSTTEngine(["Treino"])
    orch.interpreter = Mock()
    orch.interpreter.interpret.side_effect = [
        ClarificationRequired(question="Qual playlist?"), DirectReply(message="Entendi.")
    ]
    window.wake_listener.command_detected.emit("Toca minha playlist")
    wait_for(lambda: window.status_view.response_display.toPlainText() == "Entendi.")
    assert "Treino" in orch.interpreter.interpret.call_args.args[0].user_text
    assert not window._next_turn.isActive() and not orch.conversation_active
    orch.audio_capture.capture_utterance.assert_called_once()


def test_voice_confirmation_listens_and_accepts_manual_cancel(window):
    orch = window.orchestrator
    orch.interpreter = Mock()
    orch.interpreter.interpret.return_value = ExecuteActions(calls=[ToolCall(name="take_screenshot")])
    entered = threading.Event()

    def capture(**kwargs):
        entered.set()
        assert orch.audio_capture.cancel_event.wait(2)
        return AudioResult()

    orch.audio_capture.capture_utterance.side_effect = capture
    window._submit_wake_command("Tira um print")
    wait_for(lambda: entered.is_set() and window.status_view.cancel_confirm_button.isEnabled())
    assert window.wake_listener._paused
    window.status_view.cancel_confirm_button.click()
    wait_for(lambda: not window.worker.is_busy() and orch.confirmation_gate.get_active() is None)
    assert not window._next_turn.isActive()


def test_typed_clarification_does_not_start_microphone(window):
    orch = window.orchestrator
    orch.interpreter = Mock()
    orch.interpreter.interpret.return_value = ClarificationRequired(question="Qual aplicativo?")
    window.submit_text_command("Abrir")
    wait_for(lambda: not window.worker.is_busy() and not window.status_view.clarification_card.isHidden())
    assert not window._next_turn.isActive()
    orch.audio_capture.capture_utterance.assert_not_called()


def test_confirmation_waits_for_speech_then_hears_no(window):
    orch = window.orchestrator
    orch.set_silent_mode(False)
    orch.interpreter = Mock()
    orch.interpreter.interpret.return_value = ExecuteActions(calls=[ToolCall(name="take_screenshot")])
    orch.audio_capture.capture_utterance.return_value = AudioResult()
    orch.stt_engine = MockSTTEngine(["não"])
    speaking, finish = threading.Event(), threading.Event()

    def speak(message):
        speaking.set()
        assert finish.wait(2)

    orch.tts_engine = Mock()
    orch.tts_engine.speak.side_effect = speak
    results = []
    window.worker.result_ready.connect(results.append)
    window._submit_wake_command("Tire um print")
    try:
        wait_for(speaking.is_set)
        assert not window._next_turn.isActive()
        orch.audio_capture.capture_utterance.assert_not_called()
    finally:
        finish.set()
    wait_for(lambda: len(results) == 2 and not window.worker.is_busy())
    assert results[1].status == "cancelled"
    assert not orch.confirmation_gate.get_active()
    orch.audio_capture.capture_utterance.assert_called_once()


def test_direct_repeat_prompt_does_not_loop(window):
    orch = window.orchestrator
    orch.interpreter = Mock()
    orch.interpreter.interpret.return_value = DirectReply(message="Não entendi. Pode repetir?")
    orch.audio_capture.capture_utterance.return_value = AudioResult()
    orch.stt_engine = MockSTTEngine(["De novo"])
    results = []
    window.worker.result_ready.connect(results.append)
    window._submit_wake_command("Toca música")
    wait_for(lambda: len(results) == 2 and not window.wake_listener._paused)
    assert not window._next_turn.isActive()
    orch.audio_capture.capture_utterance.assert_called_once()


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


@pytest.mark.parametrize("context", [True, False])
def test_spontaneous_question(window, context):
    orch = window.orchestrator
    orch.config.followup_context = context
    orch.config.followup_limit = 1
    orch.audio_capture.capture_utterance.return_value = AudioResult()
    orch.stt_engine = MockSTTEngine(["Sim, uma de frango."])
    orch.interpreter = Mock()
    orch.interpreter.interpret.side_effect = [
        DirectReply(message="Carne e molho.\nQuer uma versão diferente?"),
        DirectReply(message="Para quantas pessoas?", expects_reply=True),
    ]
    window._submit_wake_command("Quais ingredientes preciso para fazer estrogonofe?")
    wait_for(lambda: orch.interpreter.interpret.call_count == 2 and not window.wake_listener._paused)
    ctx = orch.interpreter.interpret.call_args.args[0]
    assert bool(ctx.recent_turns) is context
    assert "frango" in ctx.user_text
    assert orch.audio_capture.capture_utterance.call_args.kwargs["start_timeout_s"] == 10
    assert not window._next_turn.isActive()


@pytest.mark.parametrize("answer", ["Não, obrigado.", ""])
def test_end_question(window, answer):
    orch = window.orchestrator
    orch.audio_capture.capture_utterance.return_value = AudioResult()
    orch.stt_engine = MockSTTEngine([answer])
    orch.interpreter = Mock()
    orch.interpreter.interpret.return_value = DirectReply(message="Quer mais detalhes?")
    window._submit_wake_command("Me explique o universo")
    wait_for(lambda: orch.audio_capture.capture_utterance.called and not window.wake_listener._paused)
    orch.interpreter.interpret.assert_called_once()
    assert not window._next_turn.isActive()


@pytest.mark.parametrize("msg,flag", [("Quer ajuda?", False), ("Quem diria?", None),
                                      ('Ele perguntou: "Quer ajuda?"', None), ("Sim.", True)])
def test_question_filter(msg, flag):
    from panda.core.orchestrator import expects_answer
    assert not expects_answer(DirectReply(message=msg, expects_reply=flag))


def test_recipe_followup_and_save(window, monkeypatch):
    from panda import research
    orch = window.orchestrator
    orch.audio_capture.capture_utterance.return_value = AudioResult()
    orch.stt_engine = MockSTTEngine(["Sim, uma de frango.", "Sim"])
    orch.interpreter = Mock()
    orch.interpreter.interpret.return_value = DirectReply(
        message="Ingredientes.\nDeseja que eu procure alguma receita específica ou ajude com mais alguma coisa?")
    draft = research.Draft(title="Frango", summary="Prato cremoso.", ingredients=["Frango"], steps=["Cozinhe."])
    search = Mock(return_value=research.SearchResult(
        draft.summary, [("Fonte", "https://example.org")], draft=draft))
    monkeypatch.setattr(research, "search", search)
    window._submit_wake_command("Quais ingredientes eu preciso para fazer estrogonofe?")
    wait_for(lambda: orch.audio_capture.capture_utterance.call_count == 2 and not window.wake_listener._paused)
    assert search.call_args.args[0] == "estrogonofe de frango"
    assert len(list((orch.config.data_dir / "Documentos").glob("*.md"))) == 1


def test_opt_out_and_keyboard(window):
    from panda.ai.ollama_client import OllamaInterpreter
    reply = OllamaInterpreter._interpret_structured_dict(
        {"kind": "reply", "message": "Frango ou carne?", "expects_reply": True}, "")
    assert reply.expects_reply
    orch = window.orchestrator
    orch.interpreter = Mock()
    orch.interpreter.interpret.return_value = reply
    for source in ("voice", "text"):
        orch.config.followup_enabled = source != "voice"
        result = orch.process_text("Quero estrogonofe", source=source, speak=False)
        window._on_pipeline_result(result)
        assert window._followup_request is None


def test_late_speech_keeps_recording(monkeypatch):
    from unittest.mock import MagicMock
    from panda.audio import capture
    backend = capture.SoundDeviceCapture()
    backend.cancel_event = threading.Event()
    sd = MagicMock()
    stream = sd.InputStream.return_value.__enter__.return_value
    stream.read.side_effect = [(b"\x00\x00" * 100, False), (b"\x00\x10" * 100, False),
                               (b"\x00\x10" * 100, False)]
    monkeypatch.setattr(backend, "_import_sounddevice", lambda: sd)
    clock = Mock()
    clock.monotonic.side_effect = [0, 1, 9.9, 11, 14]
    monkeypatch.setattr(capture, "time", clock)
    backend.capture_utterance(start_timeout_s=10, max_seconds=4)
    assert stream.read.call_count == 3


def test_writing_preview_no_focus_cancel_and_discard_late_chunks(window, monkeypatch):
    orch = window.orchestrator
    stop = Mock()
    monkeypatch.setattr(orch, "cancel_writing", stop, raising=False)
    window.floating_avatar.show()
    bubble = window.floating_avatar.bubble
    orch.on_writing_preview("")
    wait_for(lambda: bubble.isVisible())
    from PySide6.QtCore import Qt
    assert bubble.testAttribute(Qt.WA_ShowWithoutActivating)
    assert not bubble.confirm_button.isVisible()
    orch.on_writing_preview("<b>Teste</b>")
    wait_for(lambda: bubble.message_label.toPlainText() == "<b>Teste</b>")
    assert bubble.cancel_button.isVisible()
    bubble.cancel_button.click()
    stop.assert_called_once()
    orch.on_writing_preview("texto tardio")
    QApplication.processEvents()
    assert not bubble.isVisible()
    window._on_pipeline_result(PipelineResult(state=AssistantState.IDLE, status="cancelled", message="Cancelado"))
    assert window.status_view.response_display.toPlainText() == "Cancelado"
    assert window.status_view.interrupt_button.text() == "Interromper fala"
