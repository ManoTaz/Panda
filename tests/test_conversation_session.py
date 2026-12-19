from unittest.mock import Mock

import pytest
from PIL import Image

from panda.__main__ import build_orchestrator
from panda.ai.base import DirectReply, ExecuteActions
from panda.registry.schema import ToolCall
from panda.tts.sapi_tts import WindowsSapiTTSEngine


@pytest.fixture
def assistant(tmp_path):
    service, db = build_orchestrator(data_dir=tmp_path / "vault", silent_mode=True)
    service.interpreter = Mock()
    try:
        yield service
    finally:
        service.stop_conversation()
        db.close()


def action(name, **arguments):
    return ExecuteActions(calls=[ToolCall(name=name, arguments=arguments)])


def test_conversation_and_followup(assistant, tmp_path):
    folder = tmp_path / "Music"
    folder.mkdir()
    (folder / "song.mp3").touch()
    assistant.config.conversation_roots = [folder]
    assistant.process_text("Panda, ativa o modo conversa!")
    assert assistant.conversation_active
    ai = assistant.interpreter
    ai.interpret.side_effect = [action("list_folder", path="Music"), DirectReply(message="Sim.")]
    ai.summarize_inspection.return_value = "Encontrei song.mp3."
    assert assistant.process_text("O que tem em Music?").message == "Encontrei song.mp3."
    assert ai.summarize_inspection.call_args.args[1][0]["data"]["entries"][0]["name"] == "song.mp3"
    assistant.process_text("É uma música?")
    ctx = ai.interpret.call_args.args[0]
    assert ctx.conversation_active and ctx.recent_entities["last_folder"] == str(folder)
    assert ctx.recent_turns[-1].assistant_message == "Encontrei song.mp3."
    assistant.process_text("Obrigado, Panda.")
    assert not assistant.conversation_active
    assert not assistant.history_repo.list_recent()
    assert not assistant.context_window.get_entities()
    assert not assistant.context_window.get_recent_turns()


def test_persistent_choice_and_cancel_inference(assistant):
    assistant.config.conversation_temporary = False
    assistant.start_conversation()
    assistant.interpreter.interpret.return_value = DirectReply(message="Oi.")
    assistant.process_text("Olá")
    assert len(assistant.history_repo.list_recent()) == 1

    def stop(*_):
        assistant.stop_conversation()
        return action("take_screenshot")

    assistant.interpreter.interpret.side_effect = stop
    assert assistant.process_text("Print").status == "cancelled"
    assert not assistant.confirmation_gate.get_active()
    assert len(assistant.history_repo.list_recent()) == 1


def test_screenshot_requires_confirmation_and_stays_in_vault(assistant, monkeypatch):
    grab = Mock(side_effect=lambda **kwargs: Image.new("RGB", (32, 20), "green"))
    monkeypatch.setattr("PIL.ImageGrab.grab", grab)
    assistant.start_conversation()
    assistant.interpreter.interpret.return_value = action("take_screenshot")
    first = assistant.process_text("Tire um print")
    assert first.status == "awaiting_confirmation"
    assistant.process_text("não")
    grab.assert_not_called()
    assistant.process_text("Tire um print")
    assert assistant.process_text("sim").status == "success"
    grab.assert_called_once_with(all_screens=True)
    path, = (assistant.config.data_dir / "Capturas").glob("*.png")
    with Image.open(path) as image:
        assert image.size == (32, 20) and image.format == "PNG"
    assert not assistant.history_repo.list_recent()
    assistant.interpreter.summarize_inspection.assert_not_called()


def test_interrupt_sapi(monkeypatch):
    engine = WindowsSapiTTSEngine()
    voice = Mock()
    monkeypatch.setattr(engine, "_create_voice", lambda: (voice, False))
    voice.WaitUntilDone.side_effect = lambda _: engine.interrupt()
    engine.speak("Uma frase.")
    voice.Speak.assert_called_with("", 3)
