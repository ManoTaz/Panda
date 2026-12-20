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
