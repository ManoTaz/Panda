import pytest

from panda.research_references import Reference, resolve


PRICES = ["preço do PS5 no Brasil", "preço Xbox Series X no Brasil"]


@pytest.mark.parametrize("first", [
    "preço do PS5 no Brasil",
    "quanto custa um PlayStation 5 no Brasil",
    "o preço do Nintendo Switch no Brasil",
])
def test_subject_replacement_inherits_filter(first):
    assert resolve("Panda, e o Xbox Series X?", [first]) == Reference(
        "search", "preço Xbox Series X no Brasil", (0,))
    assert resolve("E o Xbox nos EUA?", [first]).query == "preço Xbox nos EUA"


def test_news_and_unambiguous_explicit_search():
    assert resolve("E sobre astronomia?", ["últimas notícias sobre IA"]).query == (
        "últimas notícias sobre astronomia")
    assert resolve("Pesquisa o preço do segundo", PRICES) == Reference(
        "search", "o preço do Xbox Series X no Brasil", (1,))
    assert resolve("Pesquise os acessórios dele", PRICES).query == (
        "os acessórios Xbox Series X no Brasil")


@pytest.mark.parametrize(("request_text", "indices"), [
    ("Qual dos dois compensa mais?", (0, 1)),
    ("E qual dos dois vale mais a pena?", (0, 1)),
    ("Qual a diferença entre eles?", (0, 1)),
    ("Compare os dois", (0, 1)),
    ("Compara o primeiro e o segundo.", (0, 1)),
    ("Qual é mais barato?", (0, 1)),
    ("Agora compare os dois", (0, 1)),
    ("Quanto custava o primeiro?", (0,)),
    ("E o segundo?", (1,)),
    ("Qual era o preço dele?", (1,)),
    ("E o preço?", (1,)),
    ("Me dá mais detalhes.", (1,)),
    ("Quais foram as fontes?", (1,)),
    ("Resuma isso", (1,)),
])
def test_answer_uses_relevant_evidence(request_text, indices):
    ref = resolve(request_text, PRICES)
    assert ref.kind == "answer"
    assert ref.indices == indices


def test_order_and_ambiguity():
    assert resolve("Compare os dois", ["notícias"] + PRICES).indices == (1, 2)
    assert resolve("Compare todos os resultados", ["notícias"] + PRICES).indices == (0, 1, 2)
    assert resolve("Qual dos três compensa mais?", ["notícias"] + PRICES).indices == (0, 1, 2)
    assert resolve("Compare os três", PRICES).kind == "clarify"
    assert resolve("Quanto custa o segundo?", ["consoles"]).indices == (0,)
    assert resolve("Pesquise o preço do segundo", ["consoles"]).kind == "clarify"
    assert resolve("Pesquise o preço do terceiro", PRICES).kind == "clarify"
    assert resolve("E o Xbox?", ["consoles"]).kind == "clarify"
    assert resolve("Qual dos dois?", []) is None


@pytest.mark.parametrize("request_text", [
    "Abra o Spotify", "E o volume?", "E o meu CPF?", "E o meu computador?",
    "Aumente o volume dele", "Clique no segundo", "Pressione o primeiro",
    "Salve essa comparação em um documento", "Compare os dois e salve",
    "Pesquise o preço do segundo no navegador", "Pesquisa sobre a Segunda Guerra Mundial",
    "Pesquise sobre astronomia", "Quais são os horários da primeira sessão?",
    "Compare Python e Ruby", "Qual a diferença entre Python e Ruby?",
    "Compare o arquivo primeiro", "Compare https://example.org e https://example.net",
    "E o C:\\Users\\Nome?", "E o e-mail nome@example.org?", "Leia a tela",
    "E o Xbox e abra o Discord", "E o Xbox e desligue meu PC",
    "E o que significa RAM?", "E a previsão do tempo?", "E o Xbox e reinicie a máquina",
])
def test_no_interception_of_other_intents(request_text):
    assert resolve(request_text, PRICES) is None
