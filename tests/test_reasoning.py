import pytest

from panda.ai.reasoning import decide, strip_override


@pytest.mark.parametrize(("text", "task", "score"), [
    ("Toca Foo Fighters.", "chat", 0),
    ("Panda, abre o Ruby.", "chat", 0),
    ("Pesquisa o preço do PS5.", "research", 0),
    ("Leia minha tela.", "vision", 0),
    ("Escreva um poema sobre amor.", "writing", 0),
    ("Abra o Ruby e escreva um poema", "chat", 2),
    ("Se estiver aberto, salve o texto", "chat", 2),
    ("Compare o PS5 com o Xbox considerando meu orçamento", "research", 3),
    ("Descubra por que meu computador está lento", "chat", 3),
    ("Analise esse código e encontre possíveis erros", "vision", 3),
    ("Faça um plano de estudos", "plan", 3),
    ("Execute a rotina", "plan", 3),
    ("Caso esteja aberto, copie o texto e salve", "chat", 4),
    ("Não funcionou, explique esse erro", "chat", 5),
    ("Organize esses documentos por assunto e remova duplicatas após minha confirmação", "chat", 7),
])
def test_auto(text, task, score):
    result = decide(text, task, "auto")
    assert result.score == score
    assert result.think == (score >= 3)
    assert not result.manual and result.reason


def test_manual_override_only_for_this_turn():
    deep = decide("PANDA, pensa com calma e me explica esse erro", "chat", "never")
    assert deep.think and deep.manual and deep.score == 5
    assert not decide("Compare A e B", "chat", "never").think
    fast = decide("Panda, me responde rapidinho quanto custa um PS5", "research", "always")
    assert not fast.think and fast.manual
    assert decide("Quanto custa?", "research", "always").think
    assert not decide("Digite pensa com calma", "writing", "auto").manual


@pytest.mark.parametrize(("request_text", "stripped"), [
    ("Panda, pensa com calma e abra o Ruby", "abra o Ruby"),
    ("Panda, me responde rapidinho quanto custa um PS5", "quanto custa um PS5"),
    ("RACIOCÍNIO ESTENDIDO: Abra o Áudio", "Abra o Áudio"),
    ("Pense  melhor,   Compare X e Y", "Compare X e Y"),
    ("Digite pensa com calma", "Digite pensa com calma"),
    ("Pense melhor", "Pense melhor"),
])
def test_strip_override(request_text, stripped):
    assert strip_override(request_text) == stripped
