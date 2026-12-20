import json

import httpx
import pytest

from panda import writing
from panda.ai.ollama_client import OllamaInterpreter


@pytest.mark.parametrize("text", [
    "Panda, digite um texto sobre amor", "Pode digitar um texto sobre o amor?",
    "Escreva um poema", "Redija um e-mail", "escreva uma função em Python",
])
def test_create(text):
    request = writing.parse_request(text)
    assert request and not request.selection and not request.query


@pytest.mark.parametrize("text", [
    "Digite: um texto sobre amor", "Digite Olá", "Traduza esse texto",
    "Traduza a seleção", "Resuma minha tela", "Pesquise o amor", "Como posso escrever um poema?",
])
def test_other_modes(text):
    assert writing.parse_request(text) is None


@pytest.mark.parametrize("text", ["corrija esse texto", "deixe isso mais profissional",
                                  "traduza para inglês", "Traduza a seleção para inglês", "traduz isso para inglês",
                                  "continue escrevendo", "resuma o trecho selecionado"])
def test_edit(text):
    assert writing.parse_request(text).selection


def test_research():
    request = writing.parse_request("Pesquise sobre o amor e escreva uma introdução nesse documento.")
    assert request.query == "o amor"
    assert request.instruction.startswith("escreva")


def test_stream(monkeypatch):
    def answer(req):
        data = json.loads(req.content)
        assert "tools" not in data and data["stream"]
        assert req.extensions["timeout"]["read"] == 180
        return httpx.Response(200, text='{"message":{"content":"A"}}\n'
                                        '{"message":{"content":"mor"},"done":true}')
    client = httpx.Client(transport=httpx.MockTransport(answer), timeout=180)
    monkeypatch.setattr(httpx, "Client", lambda **kw: client)
    chunks = []
    assert writing.generate(OllamaInterpreter(), writing.WritingRequest("um poema"),
                            on_chunk=chunks.append, cancelled=lambda: False) == "Amor"
    assert chunks == ["A", "Amor"]


def test_cancel_or_remote():
    for url in ("http://127.0.0.1:11434", "https://example.org"):
        with pytest.raises(RuntimeError):
            writing.generate(OllamaInterpreter(base_url=url), writing.WritingRequest("um poema"),
                             on_chunk=print, cancelled=lambda: True)
