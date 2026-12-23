"""Functional & safety tests for Stage 2 dynamic contextual memory."""

from __future__ import annotations

import threading

import pytest

from panda.memory_commands import parse_memory_command
from panda.research_memory import ResearchMemory, ResearchMemoryLimits
from panda.research_retrieval import is_freshness_request, is_time_sensitive, select_relevant
from panda.working_memory import WorkingMemory


# ---------------------------------------------------------------------------
# 1. Dynamic storage, limits, non-reuse of IDs & eviction protection
# ---------------------------------------------------------------------------

def test_stores_100_researches_and_evicts_respecting_limits():
    mem = ResearchMemory()
    for i in range(105):
        mem.add(
            f"Pesquisa sobre item {i}",
            f"Resumo do item {i} com valor R$ {100 + i},00 [1].",
            [(f"Fonte {i}", f"https://example.com/{i}")],
            topic=f"Topico {i % 5}",
            entities=(f"Item {i}",),
        )
    assert len(mem.items) == 100
    assert mem.stats()["evicted_count"] == 5
    # Discarded IDs are never reused and tracked.
    assert mem.was_evicted("research_01")
    assert mem.by_id("research_01") is None
    assert mem.items[-1].id == "research_105"


def test_eviction_respects_content_byte_budget():
    limits = ResearchMemoryLimits(max_items=100, max_content_bytes=4096, max_answer_chars=1500)
    mem = ResearchMemory(limits)
    for i in range(10):
        mem.add(f"Consulta {i}", "a" * 900, [("F", f"https://example.com/{i}")])
    assert mem.content_bytes <= 4096
    assert len(mem.items) < 10
    assert mem.stats()["evicted_count"] > 0


def test_eviction_protects_active_items_and_active_topic():
    limits = ResearchMemoryLimits(max_items=4)
    mem = ResearchMemory(limits)
    r1 = mem.add("especificações PlayStation 5", "PS5 [1]", [("S", "https://ex.com/1")], topic="Consoles", entities=("PS5",))
    mem.add("notícia aleatoria 1", "N1 [1]", [("S", "https://ex.com/2")], topic="Outros")
    mem.add("notícia aleatoria 2", "N2 [1]", [("S", "https://ex.com/3")], topic="Outros")
    mem.add("notícia aleatoria 3", "N3 [1]", [("S", "https://ex.com/4")], topic="Outros")

    mem.set_context_hints(active_topic="Consoles", protected_ids=(r1,))
    mem.add("notícia aleatoria 4", "N4 [1]", [("S", "https://ex.com/5")], topic="Outros")

    assert mem.by_id(r1) is not None
    assert len(mem.items) == 4


def test_adaptive_budget_expands_for_complex_compare_within_num_ctx():
    mem = ResearchMemory()
    mem.add("especificações do PS5", "PS5 " + "x" * 2800, [("PS5", "https://ex.com/ps5")])
    mem.add("especificações do Xbox Series X", "XSX " + "y" * 2800, [("XSX", "https://ex.com/xsx")])

    normal_text, _ = mem.evidence(mem.items, complex_compare=False, max_ctx_tokens=16384)
    compare_text, _ = mem.evidence(mem.items, complex_compare=True, max_ctx_tokens=16384)
    assert len(compare_text.encode("utf-8")) >= len(normal_text.encode("utf-8"))

    # Respects smaller user-configured context window without expanding it.
    tiny_text, _ = mem.evidence(mem.items, complex_compare=True, max_ctx_tokens=1500, reserved_tokens=1000)
    assert len(tiny_text.encode("utf-8")) <= int(500 * mem.limits.chars_per_token) + 64


# ---------------------------------------------------------------------------
# 2. Selective local retrieval
# ---------------------------------------------------------------------------

def test_retrieves_first_and_last_monitor_after_20_researches():
    mem = ResearchMemory()
    r_first = mem.add("monitor LG UltraGear 27 IPS", "LG 27 144Hz [1]", [("LG", "https://ex.com/lg")], topic="Monitores", entities=("LG UltraGear 27",))
    for i in range(19):
        mem.add(f"receita culinária número {i}", f"Ingredientes {i} [1]", [("R", f"https://ex.com/r{i}")], topic="Receitas")
    r_last = mem.add("monitor Samsung Odyssey OLED G8", "Odyssey OLED 175Hz [1]", [("S", "https://ex.com/odyssey")], topic="Monitores", entities=("Samsung Odyssey",))

    selected = select_relevant(
        "Compara aquele primeiro monitor que pesquisamos com o último",
        mem.items,
        max_items=2,
        mode="compare",
    )
    assert {it.id for it in selected} == {r_first, r_last}
    assert selected[0].order < selected[1].order


def test_retrieves_both_consoles_despite_unrelated_intervening_topics():
    mem = ResearchMemory()
    wm = WorkingMemory()
    r_ps5 = mem.add("especificações do PlayStation 5", "PS5 GPU 10,28 TFLOPS [1]", [("S", "https://ex.com/ps5")], topic="Consoles", entities=("PlayStation 5",))
    wm.record_research("especificações do PlayStation 5", r_ps5, topic="Consoles")
    r_xsx = mem.add("especificações do Xbox Series X", "XSX GPU 12 TFLOPS [1]", [("M", "https://ex.com/xsx")], topic="Consoles", entities=("Xbox Series X",))
    wm.record_research("especificações do Xbox Series X", r_xsx, topic="Consoles")

    for q, t in [
        ("melhores processadores 2026", "CPUs"),
        ("placas de vídeo custo benefício", "GPUs"),
        ("celulares com boa câmera", "Celulares"),
        ("monitores 4k", "Monitores"),
    ]:
        rid = mem.add(q, "Resumo [1]", [("F", f"https://ex.com/{t}")], topic=t)
        wm.record_research(q, rid, topic=t)

    selected = select_relevant(
        "Qual dos dois consoles possui hardware mais potente?",
        mem.items,
        working_memory=wm,
        max_items=2,
        mode="compare",
    )
    assert {it.id for it in selected} == {r_ps5, r_xsx}


def test_retrieves_old_item_out_of_100_researches():
    mem = ResearchMemory()
    target = mem.add("preço da NVIDIA RTX 5070", "RTX 5070 custa R$ 4.899 [1]", [("N", "https://ex.com/5070")], topic="GPUs", entities=("RTX 5070",))
    for i in range(99):
        mem.add(f"fato histórico número {i}", f"Acontecimento {i} [1]", [("H", f"https://ex.com/h{i}")], topic="História")

    selected = select_relevant("Quanto custava a RTX 5070?", mem.items, max_items=3)
    assert any(it.id == target for it in selected)


# ---------------------------------------------------------------------------
# 3. Natural memory management commands & forgetting links
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("phrase", "action", "target"),
    [
        ("Panda, esquece a última pesquisa.", "forget_last", ""),
        ("Panda, esquece tudo que pesquisamos até agora.", "forget_all", ""),
        ("Panda, esquece as pesquisas sobre monitores.", "forget_topic", "monitores"),
        ("Panda, esquece isso.", "forget_ambiguous", ""),
        ("Panda, quais assuntos pesquisamos até agora?", "list_topics", ""),
        ("Panda, quais foram as últimas pesquisas?", "list_recent", ""),
        ("Panda, retoma a primeira pesquisa.", "resume_first", ""),
        ("Panda, volta naquele assunto sobre o PlayStation.", "resume_topic", "playstation"),
        ("Panda, mostra as fontes daquela pesquisa.", "show_sources", ""),
    ],
)
def test_parse_memory_commands(phrase, action, target):
    cmd = parse_memory_command(phrase)
    assert cmd is not None
    assert cmd.action == action
    assert cmd.target == target


def test_forget_topic_cleans_working_memory_links_and_clarification():
    mem = ResearchMemory()
    wm = WorkingMemory()
    r_mon = mem.add("monitor LG 27", "LG 27 [1]", [("LG", "https://ex.com/lg")], topic="Monitores", entities=("LG 27",))
    r_ps5 = mem.add("PlayStation 5", "PS5 [1]", [("S", "https://ex.com/ps5")], topic="Consoles", entities=("PlayStation 5",))
    wm.record_research("monitor LG 27", r_mon, topic="Monitores", entities=("LG 27",))
    wm.record_research("PlayStation 5", r_ps5, topic="Consoles", entities=("PlayStation 5",))
    wm.set_clarification("Qual monitor?", original_request="monitor", evidence_ids=(r_mon,), entities=("LG 27",))

    removed = mem.remove_matching("monitores")
    assert [it.id for it in removed] == [r_mon]
    wm.forget_research_ids({it.id for it in removed})

    assert wm.entity_by_name("LG 27") is None
    assert wm.entity_by_name("PlayStation 5") is not None
    assert wm.peek_clarification() is None
    assert mem.was_evicted(r_mon)


# ---------------------------------------------------------------------------
# 4. Freshness & time-sensitive detection
# ---------------------------------------------------------------------------

def test_freshness_requests_bypass_cache():
    for text in [
        "pesquise novamente o preço da RTX 5070",
        "veja se o preço mudou",
        "atualize essa informação",
        "confira as notícias mais recentes",
        "procure outras fontes",
    ]:
        assert is_freshness_request(text) is True

    assert is_freshness_request("Compara os dois consoles") is False
    assert is_time_sensitive("Qual o preço da RTX 5070?") is True
    assert is_time_sensitive("Quem foi Ada Lovelace?") is False


# ---------------------------------------------------------------------------
# 5. Thread safety / concurrency & session isolation
# ---------------------------------------------------------------------------

def test_concurrent_adds_and_reads_are_thread_safe():
    mem = ResearchMemory()
    errors: list[Exception] = []

    def writer(start: int) -> None:
        try:
            for i in range(start, start + 25):
                mem.add(f"Consulta {i}", f"Resposta {i} [1]", [("F", f"https://ex.com/{i}")])
        except Exception as exc:
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(30):
                items = mem.items
                if items:
                    select_relevant("Consulta 10", items, max_items=3)
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=writer, args=(0,)),
        threading.Thread(target=writer, args=(25,)),
        threading.Thread(target=reader),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(mem.items) == 50


def test_session_isolation_separate_memories():
    session_a = ResearchMemory()
    session_b = ResearchMemory()
    session_a.add("Segredo A", "Dado A [1]", [("A", "https://ex.com/a")])
    assert session_b.items == ()
    assert len(session_a.items) == 1
