"""Local, deterministic selective retrieval for ResearchMemory.

No vector DB, no embeddings, no auxiliary models: uses normalized text overlap,
entity matching, topic/attribute signals, explicit ordinal/temporal references,
and relation boosting. Designed to stay well under 10 ms even with 100 items.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Sequence

from panda.research_memory import ResearchItem
from panda.working_memory import WorkingMemory

_STOPWORDS = frozenset({
    "que", "qual", "quais", "como", "onde", "quando", "quem", "por", "para", "pra",
    "com", "sem", "sobre", "entre", "dos", "das", "nos", "nas", "uma", "uns", "umas",
    "ele", "ela", "eles", "elas", "esse", "essa", "isso", "este", "esta", "isto",
    "aquele", "aquela", "aquilo", "meu", "minha", "seu", "sua", "mais", "menos",
    "muito", "pouco", "tudo", "todo", "toda", "todos", "todas", "foi", "era", "sao",
    "tem", "ter", "sta", "esta", "estao", "estavamos", "vamos", "pode", "poderia",
    "agora", "hoje", "ontem", "depois", "antes", "ainda", "tambem", "apenas", "aqui",
    "pesquisa", "pesquise", "pesquisar", "pesquisamos", "busca", "busque", "procura",
    "procure", "fala", "fale", "mostra", "mostre", "diz", "diga", "compara", "compare",
    "comparar", "comparacao", "diferenca", "diferencas", "dois", "duas", "outro", "outra",
    "voltando", "assunto", "resumo", "resuma", "detalhes", "fontes", "panda", "favor",
})

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")

_FRESHNESS_RE = re.compile(
    r"\b(?:pesquis[ae]r? (?:de novo|novamente)|busqu[ae] (?:de novo|novamente)|"
    r"vej[ae] se (?:o )?pre[çc]o mudou|pre[çc]o mudou|atualiz[ae]r?|not[ií]cias mais recentes|"
    r"mais recentes|novas fontes|outras fontes|procure outras fontes|confir[ae] novamente|"
    r"repesquis\w*)\b",
    re.I,
)

_TIME_SENSITIVE_RE = re.compile(
    r"\b(?:pre[çc]o|valor|custo|custa|quanto|cota[çc][aã]o|d[oó]lar|euro|a[çc][oõ]es|"
    r"not[ií]cias?|novidades?|lan[çc]amento|dispon[ií]vel|disponibilidade|estoque|promo[çc][aã]o)\b",
    re.I,
)

_ORDINAL_FIRST_RE = re.compile(r"\bprimeir[oa]\b", re.I)
_ORDINAL_LAST_RE = re.compile(r"\b(?:ultim[oa]|mais recente)\b", re.I)
_ORDINAL_SECOND_RE = re.compile(r"\bsegund[oa]\b", re.I)
_ORDINAL_PENULT_RE = re.compile(r"\bpenultim[oa]\b", re.I)

_ATTRIBUTE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "hardware": ("especificacoes", "cpu", "gpu", "ram", "memoria", "armazenamento", "ssd", "tflops", "potente"),
    "especificacoes": ("hardware", "ficha", "cpu", "gpu", "ram", "memoria", "armazenamento", "ssd", "potente"),
    "memoria": ("ram", "gddr", "armazenamento", "ssd", "gb", "tb", "especificacoes"),
    "potente": ("gpu", "cpu", "tflops", "hardware", "especificacoes", "desempenho"),
    "preco": ("valor", "custa", "custo", "assinatura", "mensalidade", "barato", "caro", "reais"),
    "assinatura": ("assinaturas", "mensalidade", "plano", "planos", "preco", "valor", "custa"),
    "armazenamento": ("ssd", "hd", "gb", "tb", "espaco", "memoria"),
    "noticia": ("noticias", "novidades", "atualizacao", "recente"),
}

_TOPIC_HINTS: dict[str, tuple[str, ...]] = {
    "console": ("console", "consoles", "playstation", "ps5", "xbox", "series", "nintendo", "switch"),
    "assinatura": ("assinatura", "assinaturas", "game pass", "gamepass", "playstation plus", "ps plus"),
    "monitor": ("monitor", "monitores", "tela", "display", "oled", "ips", "144hz", "240hz"),
    "gpu": ("rtx", "rx", "geforce", "radeon", "placa de video", "nvidia", "amd"),
    "celular": ("celular", "celulares", "smartphone", "iphone", "galaxy", "samsung", "pixel"),
    "cpu": ("processador", "processadores", "ryzen", "core i", "intel", "cpu"),
}


def _fold(text: str) -> str:
    lowered = unicodedata.normalize("NFD", " ".join(text.split()).casefold())
    return "".join(ch for ch in lowered if not unicodedata.combining(ch))


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(_fold(text)) if t not in _STOPWORDS]


def is_freshness_request(text: str) -> bool:
    """True when the user explicitly asks to refresh or re-fetch from the web."""
    return bool(_FRESHNESS_RE.search(text))


def is_time_sensitive(text: str) -> bool:
    """True when the topic's accuracy depends on recency (prices, news, stock)."""
    return bool(_TIME_SENSITIVE_RE.search(text))


def _expand_attributes(tokens: Iterable[str]) -> set[str]:
    expanded = set(tokens)
    for tok in list(expanded):
        for key, syns in _ATTRIBUTE_SYNONYMS.items():
            if tok == key or tok in syns:
                expanded.add(key)
                expanded.update(syns)
    return expanded


def _detect_topic_hint(folded_query: str) -> str:
    for hint, keywords in _TOPIC_HINTS.items():
        if any(kw in folded_query for kw in keywords):
            return hint
    return ""


def _matches_topic_hint(item_haystack: str, hint: str) -> bool:
    keywords = _TOPIC_HINTS.get(hint)
    if not keywords:
        return False
    return any(kw in item_haystack for kw in keywords)


def _select_ordinal_targets(
    folded_query: str,
    items: Sequence[ResearchItem],
    query_tokens: list[str],
) -> list[ResearchItem]:
    """Resolve explicit ordinal references like 'primeiro monitor' and 'último'."""
    if not items:
        return []
    # Filter by topical noun if mentioned (e.g., "monitor", "console").
    hint = _detect_topic_hint(folded_query)
    if hint:
        pool = [it for it in items if _matches_topic_hint(_fold(f"{it.topic} {it.query} {it.resolved_query} {' '.join(it.entities)}"), hint)]
    else:
        pool = []
    if not pool:
        # Try matching a strong non-ordinal token (e.g. "primeiro notebook").
        topic_tokens = [t for t in query_tokens if t not in {"primeiro", "primeira", "segundo", "segunda", "ultimo", "ultima", "penultimo", "penultima"}]
        if topic_tokens:
            matched = [
                it for it in items
                if any(t in _fold(f"{it.topic} {it.query} {it.resolved_query} {' '.join(it.entities)}") for t in topic_tokens)
            ]
            if matched:
                pool = matched
    if not pool:
        pool = list(items)

    targets: list[ResearchItem] = []
    if _ORDINAL_FIRST_RE.search(folded_query):
        targets.append(pool[0])
    if _ORDINAL_SECOND_RE.search(folded_query) and len(pool) >= 2:
        targets.append(pool[1])
    if _ORDINAL_PENULT_RE.search(folded_query) and len(pool) >= 2:
        targets.append(pool[-2])
    if _ORDINAL_LAST_RE.search(folded_query):
        targets.append(pool[-1])
    return targets


def select_relevant(
    query: str,
    items: Sequence[ResearchItem],
    *,
    working_memory: WorkingMemory | None = None,
    entities: Iterable[str] = (),
    attributes: Iterable[str] = (),
    max_items: int = 5,
    mode: str = "answer",
) -> list[ResearchItem]:
    """Select the most relevant items from ResearchMemory, in chronological order.

    Explicit ordinal/entity references always outrank simple recency.
    """
    if not items or max_items <= 0:
        return []
    if len(items) <= max_items and mode == "all":
        return list(items)

    folded_query = _fold(query)
    q_tokens = _tokens(query)
    q_token_set = set(q_tokens)
    attr_tokens = _expand_attributes([*_tokens(" ".join(attributes)), *q_tokens])
    topic_hint = _detect_topic_hint(folded_query)

    # Explicit entities from caller + folded query overlap with WorkingMemory entities.
    explicit_entities: list[str] = [_fold(e) for e in entities if _fold(e)]
    active_topic = _fold(working_memory.topic) if working_memory and working_memory.topic else ""
    secondary_topics = (
        {_fold(t) for t in working_memory.compact_context().get("secondary_topics", ())}
        if working_memory else set()
    )
    if working_memory:
        for rec in working_memory.entities:
            for candidate in (rec.name, *rec.aliases):
                cand_f = _fold(candidate)
                if cand_f and cand_f in folded_query and cand_f not in explicit_entities:
                    explicit_entities.append(cand_f)

    # 1. Explicit ordinal targets (highest priority).
    ordinal_targets = _select_ordinal_targets(folded_query, items, q_tokens)
    ordinal_ids = {it.id for it in ordinal_targets}

    # Build lightweight IDF over the current pool.
    doc_freq: dict[str, int] = {}
    item_meta: list[tuple[str, set[str], set[str]]] = []
    for item in items:
        haystack = _fold(" ".join([item.topic, item.query, item.resolved_query, *item.entities]))
        toks = set(_tokens(haystack))
        ans_toks = set(_tokens(item.answer[:600]))
        item_meta.append((haystack, toks, ans_toks))
        for tok in toks:
            doc_freq[tok] = doc_freq.get(tok, 0) + 1

    total_docs = len(items)
    max_order = max((it.order for it in items), default=1) or 1

    scored: list[tuple[float, int, ResearchItem]] = []
    for idx, item in enumerate(items):
        haystack, toks, ans_toks = item_meta[idx]
        score = 0.0

        # Explicit ordinal match dominates.
        if item.id in ordinal_ids:
            score += 100.0

        # Explicit entity mention match.
        entity_hits = sum(1 for ent in explicit_entities if ent and ent in haystack)
        score += entity_hits * 25.0

        # Category/topic hint match (e.g., "consoles" -> PS5, Xbox; "assinaturas" -> Game Pass, PS Plus).
        if topic_hint and _matches_topic_hint(haystack, topic_hint):
            score += 20.0

        # Active & secondary topic match from WorkingMemory.
        item_topic_f = _fold(item.topic)
        if active_topic and item_topic_f and (active_topic in item_topic_f or item_topic_f in active_topic):
            score += 6.0
        elif item_topic_f and item_topic_f in secondary_topics:
            score += 3.0

        # Textual similarity (IDF-lite on query/entity metadata).
        for tok in q_token_set:
            if tok in toks:
                idf = math.log((total_docs + 1.0) / (doc_freq.get(tok, 0) + 1.0)) + 1.0
                score += 4.5 * idf
            elif tok in ans_toks:
                score += 1.2

        # Attribute overlap (weaker tie-breaker, checks summary lightly).
        attr_overlap = len(attr_tokens & (toks | ans_toks))
        if attr_overlap:
            score += min(attr_overlap, 4) * 0.9

        # Gentle recency tie-breaker (max 0.8, never beats entity/topic/ordinal signals).
        recency = item.order / max_order
        score += recency * 0.8

        # Small boost for items related to already-matched ordinal items.
        if ordinal_ids and any(rid in ordinal_ids for rid in item.related_ids):
            score += 3.0

        scored.append((score, idx, item))

    # Pick top max_items by score, then return in original chronological order.
    scored.sort(key=lambda entry: (entry[0], entry[2].order), reverse=True)
    if mode == "compare" and len(ordinal_targets) >= 2:
        chosen = list({it.id: it for it in ordinal_targets}.values())[:max_items]
        for _, _, it in scored:
            if len(chosen) >= max_items:
                break
            if all(c.id != it.id for c in chosen) and _ > 4.0:
                chosen.append(it)
    else:
        chosen = [entry[2] for entry in scored[:max_items] if entry[0] > 0.8 or len(ordinal_targets) == 0]
        if not chosen:
            chosen = [items[-1]]

    chosen.sort(key=lambda it: (it.order, it.id))
    return chosen[:max_items]
