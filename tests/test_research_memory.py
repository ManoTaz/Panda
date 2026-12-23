from dataclasses import FrozenInstanceError

import pytest

from panda.research_memory import DEFAULT_LIMITS, ResearchMemory, ResearchMemoryLimits


def test_bounded_chronological_snapshots_and_clear():
    memory = ResearchMemory(ResearchMemoryLimits(max_items=5, max_answer_chars=1500))
    for n in range(7):
        memory.add(f"Busca {n}", "texto" * 400, [])
    assert [item.query for item in memory.items] == [f"Busca {n}" for n in range(2, 7)]
    assert all(len(item.answer) == 1500 for item in memory.items)
    with pytest.raises(FrozenInstanceError):
        memory.items[0].query = "mudou"
    memory.clear()
    assert memory.items == ()
    assert memory.evidence(memory.items) == ("", [])


def test_default_stage2_limits_hold_100_items_and_3000_chars():
    assert DEFAULT_LIMITS.max_items == 100
    assert DEFAULT_LIMITS.max_content_bytes == 5 * 1024 * 1024
    assert DEFAULT_LIMITS.max_answer_chars == 3000
    assert DEFAULT_LIMITS.max_sources_per_item == 5
    assert DEFAULT_LIMITS.max_retrieved_items == 5
    assert DEFAULT_LIMITS.evidence_token_budget == 2048


def test_source_numbers_are_local_to_evidence_selection():
    memory = ResearchMemory()
    alpha = ("Alfa", "https://example.org/a")
    beta = ("Beta", "https://example.org/b")
    gamma = ("Gama", "https://example.org/c")
    sources = [alpha, beta]
    memory.add("Primeira", "Primeiro [1] e [2].", sources)
    sources.clear()
    memory.add("Segunda", "Juntos [1, 2, 1]. Inválida [3].",
               [gamma, ("Outro título", beta[1])])
    text, links = memory.evidence(memory.items)
    assert links == [alpha, beta, gamma]
    assert "Primeiro [1] e [2]." in text
    assert "Juntos [3, 2]. Inválida ." in text
    assert "https://" not in text
    text, links = memory.evidence(memory.items[1:])
    assert links == list(memory.items[1].sources)
    assert "Juntos [1, 2]." in text and "Primeiro" not in text


def test_budget_balanced_across_utf8_queries_and_results():
    memory = ResearchMemory()
    for n in range(5):
        links = [(f"Item {j}", f"https://example.org/{n}/{j}") for j in range(5)]
        memory.add(f"Busca {n}" + "Á" * 350, f"Preço {n} [5] " + "🦊" * 2000, links)
    text, links = memory.evidence(memory.items, token_budget=640)
    assert len(text.encode("utf-8")) <= int(640 * DEFAULT_LIMITS.chars_per_token)
    assert len(links) == 25
    assert "\ufffd" not in text
    for n in range(5):
        assert f"Busca {n}" in text and f"Preço {n} [{(n+1)*5}]" in text


def test_short_items_return_unused_space_without_shuffling():
    memory = ResearchMemory()
    memory.add("A", "x" * 1500, [])
    memory.add("B", "curto", [])
    text, links = memory.evidence(memory.items)
    assert links == []
    assert "x" * 1500 in text
    assert text.endswith("curto")


def test_empty_or_missing_answers_never_displace_valid_items():
    memory = ResearchMemory()
    memory.add("A", "texto", [])
    memory.add("sem resumo", " ", [])
    memory.add("erro", "NEED_REGION", [])
    memory.add("  ", "sem consulta", [])
    assert len(memory.items) == 1


@pytest.mark.parametrize("tail", ["R$ 2.590,89", "[1, 2, 3]"])
def test_never_pass_a_partial_price_or_citation_to_the_model(tail):
    memory = ResearchMemory()
    memory.add("Produto", "a" * 2992 + " " + tail, [])
    assert memory.items[0].answer.endswith("a…")
