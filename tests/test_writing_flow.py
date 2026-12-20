from unittest.mock import Mock
import pytest

from panda import writing, writing_input, research
from panda.ai.ollama_client import OllamaInterpreter
from panda.core.orchestrator import PandaOrchestrator


@pytest.fixture
def editor(action_deps, monkeypatch):
    keys = ("config", "db", "settings_repo", "apps_repo", "sites_repo",
            "routines_repo", "history_repo", "registry", "confirmation_gate")
    app = PandaOrchestrator(**{k: getattr(action_deps, k) for k in keys},
                            interpreter=OllamaInterpreter(), tts_engine=Mock())
    app.interpreter.interpret = Mock(side_effect=AssertionError("unexpected tools"))
    monkeypatch.setattr(writing_input, "target", Mock(return_value=writing_input.Target((1, 2, "Editor"), 3)))
    monkeypatch.setattr(writing_input, "insert", Mock())
    monkeypatch.setattr(writing_input, "read_selection", Mock(return_value="Texto inicial"))
    monkeypatch.setattr(writing, "generate", Mock(return_value="Primeira versão"))
    return app


def test_revise_then_insert(editor):
    first = editor.process_text("Panda, digite um texto sobre amor.", source="voice")
    assert first.confirmation_token and first.transcript
    assert "Primeira versão" not in editor.tts_engine.speak.call_args.args[0]
    writing.generate.return_value = "Segunda versão"
    second = editor.process_text("Deixa ele mais poético.", source="voice")
    assert second.confirmation_token and first.confirmation_token != second.confirmation_token
    assert writing.generate.call_args.kwargs["original"] == "Primeira versão"
    editor.confirm_pending(first.confirmation_token, True)
    writing_input.insert.assert_not_called()
    editor.process_text("Sim", source="voice")
    writing_input.insert.assert_called_once_with(writing_input.target(), "Segunda versão", original="")


def test_selection(editor):
    result = editor.process_text("Corrija esse texto")
    assert writing.generate.call_args.kwargs["original"] == "Texto inicial"
    editor.confirm_pending(result.confirmation_token, True)
    assert writing_input.insert.call_args.kwargs["original"] == "Texto inicial"


def test_search_and_reject(editor, monkeypatch):
    search = Mock(return_value=research.SearchResult("Evidência", [("Fonte", "https://example.org")]))
    monkeypatch.setattr(research, "search", search)
    result = editor.process_text("Pesquise sobre o amor e escreva uma introdução nesse documento.")
    assert result.sources and writing.generate.call_args.kwargs["evidence"] == "Evidência"
    editor.confirm_pending(result.confirmation_token, False)
    writing_input.insert.assert_not_called()


def test_cancel_while_streaming(editor):
    editor.on_writing_preview = lambda text: editor.cancel_writing() if text else None
    def generate(*args, **kwargs):
        kwargs["on_chunk"]("Parcial")
        return "Final"
    writing.generate.side_effect = generate
    assert editor.process_text("Escreva uma carta").status == "cancelled"
    assert not editor.confirmation_gate.get_active()
    writing_input.insert.assert_not_called()


def test_focus_change(editor):
    writing_input.target.side_effect = [writing_input.target(), writing_input.Target((11,22,"Outro"), 4)]
    assert editor.process_text("Escreva um poema").status == "cancelled"
    assert not editor.confirmation_gate.get_active()


@pytest.mark.parametrize("verb", ["Deixa", "Deixe"])
@pytest.mark.parametrize("verified", [True, None])
def test_voice_select_revise_confirm(editor, monkeypatch, verb, verified):
    from panda import verification
    writing_input.insert.return_value = verified
    first = editor.process_text(f"{verb} isso mais profissional.", source="voice")
    assert first.outcome == "waiting" and first.transcript
    assert writing.generate.call_args.kwargs["original"] == "Texto inicial"
    writing.generate.return_value = "Segunda versão"
    second = editor.process_text("Pode deixar isso mais formal?", source="voice")
    assert second.outcome == "waiting"
    assert writing.generate.call_args.kwargs["original"] == "Primeira versão"
    writing_input.read_selection.assert_called_once()
    result = editor.process_text("Sim", source="voice")
    assert result.outcome == ("verified" if verified else "sent")
    writing_input.insert.assert_called_once_with(writing_input.target(), "Segunda versão", original="Texto inicial")
    image = Mock()
    editor.vision_capture = Mock(return_value=[image])
    monkeypatch.setattr(verification, "extract_text", lambda _: ("Segunda versão", True))
    check = editor.process_text("Confere na tela se o texto foi inserido.")
    assert check.outcome == "verified"
    image.close.assert_called_once()
    writing_input.insert.assert_called_once()


def test_ocr_indicators(editor, monkeypatch):
    from panda import verification
    editor.vision_capture = Mock(return_value=[Mock()])
    monkeypatch.setattr(verification, "extract_text", lambda _: ("Arquivo salvo com sucesso", True))
    assert editor.process_text("Confira na tela se aparece arquivo salvo").outcome == "verified"
    assert editor.process_text("Confira na tela se aparece erro").outcome == "inconclusive"
    assert editor.process_text("Confira se o texto foi inserido").outcome == "inconclusive"
    assert editor.vision_capture.call_count == 2
    writing_input.insert.assert_not_called()


def test_failed_insertion_no_retry(editor):
    writing_input.insert.side_effect = RuntimeError("A seleção mudou.")
    editor.process_text("Deixa isso mais profissional.", source="voice")
    result = editor.process_text("Sim", source="voice")
    assert result.outcome == "failed"
    writing_input.insert.assert_called_once()


def test_force_always_prompts(editor, action_deps):
    from panda.actions.apps import register_apps_actions
    from panda.ai.base import ExecuteActions
    from panda.registry.schema import ToolCall
    register_apps_actions(editor.registry, action_deps)
    editor.config.confirm_close_app = False
    editor.interpreter.interpret = Mock(return_value=ExecuteActions(calls=[
        ToolCall(name="close_app", arguments={"app_name": "Editor de teste", "force": True})
    ]))
    result = editor.process_text("Feche o aplicativo Editor de teste à força", speak=False)
    assert result.outcome == "waiting"
    assert "não salvas" in result.confirmation_prompt
    editor.confirm_pending(result.confirmation_token, False, speak=False)
