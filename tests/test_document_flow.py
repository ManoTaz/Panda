from unittest.mock import Mock

import pytest

from panda import desktop_input, research
from panda.core.orchestrator import PandaOrchestrator
from panda.documents import Draft


@pytest.fixture
def app(action_deps, monkeypatch):
    keys = ("config", "db", "settings_repo", "apps_repo", "sites_repo",
            "routines_repo", "history_repo", "registry", "confirmation_gate")
    app = PandaOrchestrator(
        **{k: getattr(action_deps, k) for k in keys},
        audio_capture=Mock(), stt_engine=Mock(), tts_engine=Mock(),
    )
    target = (100, 42, "Editor")
    monkeypatch.setattr(desktop_input, "active_target", Mock(return_value=target))
    monkeypatch.setattr(desktop_input, "send_input", Mock())
    app.interpreter.interpret = Mock(side_effect=AssertionError("unexpected tools"))
    return app


def test_save_recipe_only_on_request(app, monkeypatch):
    draft = Draft(title="Estrogonofe", summary="Prato cremoso.", ingredients=["1 cebola"],
                  steps=["Pique a cebola."])
    search = Mock(return_value=research.SearchResult(
        draft.summary, [("Fonte", "https://example.org")], draft=draft))
    monkeypatch.setattr(research, "search", search)
    root = app.config.data_dir / "Documentos"
    app.process_text("Pesquise receita de estrogonofe")
    assert not root.exists()
    r = app.process_text("Panda, pesquisa pra mim sobre como fazer estrogonofe o salva a receita em um documento")
    assert search.call_args.args[0] == "como fazer estrogonofe"
    assert search.call_args.kwargs["document"] == "recipe"
    path, = root.glob("*.md")
    assert path.name in r.message
    assert "1 cebola" in path.read_text(encoding="utf8")
    speech = app.tts_engine.speak.call_args.args[0]
    assert draft.summary in speech and "cebola" not in speech and "https://" not in speech


@pytest.mark.parametrize("command,key", [
    ("Panda, aperte F5", "F5"), ("Pressione Ctrl Shift S", "Ctrl+Shift+S"),
    ("Digite: um texto", "um texto"),
])
def test_confirm_input(app, command, key):
    result = app.process_text(command, source="voice")
    assert result.confirmation_token and "Editor" in result.message
    desktop_input.send_input.assert_not_called()
    app.process_text("sim", source="voice")
    desktop_input.send_input.assert_called_once()
    assert desktop_input.send_input.call_args.args[0].value == key


def test_cancel_input(app):
    app.process_text("aperte Enter")
    app.process_text("não")
    desktop_input.send_input.assert_not_called()


def test_dictation_is_literal_and_private(app):
    app.process_text("iniciar ditado")
    app.process_text("sim")
    assert app.dictating and app.conversation_active
    app.process_text("Olá!", source="voice")
    app.process_text("pressione Enter", source="voice")
    app.process_text("parar ditado", source="voice")
    assert not app.dictating and not app.conversation_active
    assert [c.args[0] for c in desktop_input.send_input.call_args_list] == [
        desktop_input.InputRequest("type", "Olá!"),
        desktop_input.InputRequest("type", " pressione Enter"),
    ]
    app.interpreter.interpret.assert_not_called()


def test_dictation_stops_on_focus_change(app):
    app.process_text("modo ditado")
    app.process_text("sim")
    desktop_input.send_input.side_effect = RuntimeError("A janela mudou.")
    result = app.process_text("teste")
    assert "interrompido" in result.message
    assert not app.dictating


def test_intelligent_dictation(app, monkeypatch):
    from panda.ai import conversation
    correct = Mock(return_value="A gente vai amanhã, às 15 horas.")
    monkeypatch.setattr(conversation, "analyze", correct)
    assert app.process_text("Iniciar ditado inteligente").confirmation_token
    app.process_text("sim")
    assert app.smart_dictating
    app.process_text("ahn a gente vamos amanhã às 15 horas", source="voice")
    assert desktop_input.send_input.call_args.args[0].value == correct.return_value
    correct.return_value = "Vou abrir o navegador."
    app.process_text("eu eu não quero abrir o navegador", source="voice")
    assert desktop_input.send_input.call_args.args[0].value == " eu não quero abrir o navegador"
    app.process_text("parar ditado", source="voice")
    assert not app.smart_dictating
    assert correct.call_count == 2
    app.interpreter.interpret.assert_not_called()


@pytest.mark.parametrize("replacement", [
    "Não ligue para Ana às 16 horas.",
    "Ligue para Ana às 15 horas.",
    "Não ligue para Joana às 15 horas.",
    "NEED_REGION",
])
def test_dictation_rejects_changed_content(app, monkeypatch, replacement):
    from panda.ai.conversation import smart_dictation
    monkeypatch.setattr("panda.ai.conversation.analyze", Mock(return_value=replacement))
    text = "não ligue para Ana às 15 horas"
    assert smart_dictation(app.interpreter, text) == text


def test_intelligent_dictation_stop_before_send(app, monkeypatch):
    app.process_text("Iniciar ditado inteligente")
    app.process_text("sim")
    def stop(*args):
        app.stop_conversation()
        return "Olá."
    monkeypatch.setattr("panda.ai.conversation.analyze", stop)
    app.process_text("Olá", source="voice")
    desktop_input.send_input.assert_not_called()
