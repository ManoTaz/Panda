"""Dynamic, bounded, in-memory research notes for one active call.

Treat evidence as untrusted text. Only pass it to the tool-free answer path.
The owner clears this store when a call ends.

Note on memory accounting:
`ResearchMemoryLimits.max_content_bytes` bounds the UTF-8 encoded size of stored
content (queries, resolved queries, summaries, topics, entities, source titles
and URLs, and metadata fields). Actual Python process RAM usage is higher due
to object headers, tuples/dicts, locks, and inverted index overhead.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import islice
from threading import Lock
from typing import Any

Source = tuple[str, str]

_CITATION = re.compile(r"\[([\d, ]+)\]")
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


def _fold(text: str) -> str:
    lowered = unicodedata.normalize("NFD", " ".join(text.split()).casefold())
    return "".join(ch for ch in lowered if not unicodedata.combining(ch))


def estimate_tokens(text: str, chars_per_token: float = 3.2) -> int:
    """Conservative token estimate without heavy tokenizer dependencies."""
    if not text:
        return 0
    return max(1, int(len(text) / max(chars_per_token, 1.0)) + 1)


@dataclass(frozen=True, slots=True)
class ResearchMemoryLimits:
    """Centralized, configurable limits for ephemeral research storage."""

    max_items: int = 100
    max_content_bytes: int = 5 * 1024 * 1024  # 5 MB UTF-8 content budget
    max_answer_chars: int = 3000
    max_query_chars: int = 350
    max_sources_per_item: int = 5
    max_source_title_chars: int = 140
    max_retrieved_items: int = 5
    evidence_token_budget: int = 2048
    compare_token_budget: int = 3200
    chars_per_token: float = 3.2
    reserved_ctx_tokens: int = 4096
    default_num_ctx: int = 16384


DEFAULT_LIMITS = ResearchMemoryLimits()


@dataclass(frozen=True, slots=True)
class ResearchItem:
    query: str
    answer: str
    sources: tuple[Source, ...]
    id: str = ""
    resolved_query: str = ""
    topic: str = ""
    entities: tuple[str, ...] = ()
    created_at: float = 0.0
    order: int = 0
    last_accessed: float = 0.0
    partial: bool = False
    related_ids: tuple[str, ...] = ()


def _item_content_bytes(item: ResearchItem) -> int:
    size = (
        len(item.id.encode("utf-8"))
        + len(item.query.encode("utf-8"))
        + len(item.resolved_query.encode("utf-8"))
        + len(item.topic.encode("utf-8"))
        + len(item.answer.encode("utf-8"))
    )
    for ent in item.entities:
        size += len(ent.encode("utf-8"))
    for title, url in item.sources:
        size += len(title.encode("utf-8")) + len(url.encode("utf-8"))
    for rid in item.related_ids:
        size += len(rid.encode("utf-8"))
    return size


def _truncated(prefix: str) -> str:
    # A fragment such as "R$ 2.5…" could mislead a price comparison.
    prefix = re.sub(r"\[[\d, ]*$", "", prefix)
    prefix = re.sub(r"(?<![\d.,])(?:R\$\s*)?\d[\d.,]*$", "", prefix)
    return prefix.rstrip() + "…"


def _clip(data: bytes, budget: int) -> str:
    if budget <= 0:
        return ""
    if len(data) <= budget:
        return data.decode("utf-8", errors="ignore")
    if budget <= 3:
        return "…"
    prefix = data[: budget - 3].decode("utf-8", errors="ignore")
    return _truncated(prefix)


def _renumber(text: str, refs: dict[str, int]) -> str:
    def replace(match: re.Match) -> str:
        numbers = re.findall(r"\d+", match[1])
        # Drop unknown local references, which might match another item's source.
        mapped = dict.fromkeys(str(refs[n]) for n in numbers if n in refs)
        return "[" + ", ".join(mapped) + "]" if mapped else ""

    return _CITATION.sub(replace, text)


def _entity_tokens(item: ResearchItem) -> set[str]:
    tokens: set[str] = set()
    for text in (item.topic, item.query, item.resolved_query, *item.entities):
        folded = _fold(text)
        if folded:
            tokens.update(_TOKEN_RE.findall(folded))
    return tokens


def _format_timestamp(ts: float) -> str:
    if ts <= 0:
        return ""
    return time.strftime("%d/%m %H:%M", time.localtime(ts))


class ResearchMemory:
    """Thread-safe, dynamically bounded research evidence store for one call."""

    def __init__(self, limits: ResearchMemoryLimits | None = None) -> None:
        self.limits = limits or DEFAULT_LIMITS
        self._items: list[ResearchItem] = []
        self._by_id: dict[str, ResearchItem] = {}
        self._entity_index: dict[str, set[str]] = {}
        self._evicted_ids: set[str] = set()
        self._protected_ids: set[str] = set()
        self._active_topic: str = ""
        self._next_id = 1
        self._next_order = 1
        self._content_bytes = 0
        self._lock = Lock()

    @property
    def items(self) -> tuple[ResearchItem, ...]:
        with self._lock:
            return tuple(self._items)

    @property
    def ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(item.id for item in self._items if item.id)

    @property
    def content_bytes(self) -> int:
        with self._lock:
            return self._content_bytes

    def stats(self) -> dict[str, Any]:
        with self._lock:
            topics: list[str] = []
            seen: set[str] = set()
            for item in self._items:
                if item.topic:
                    key = _fold(item.topic)
                    if key not in seen:
                        seen.add(key)
                        topics.append(item.topic)
            return {
                "count": len(self._items),
                "content_bytes": self._content_bytes,
                "max_items": self.limits.max_items,
                "max_content_bytes": self.limits.max_content_bytes,
                "evicted_count": len(self._evicted_ids),
                "topics": topics,
            }

    def set_context_hints(
        self,
        *,
        active_topic: str = "",
        protected_ids: Iterable[str] = (),
    ) -> None:
        """Inform eviction scoring without coupling directly to WorkingMemory."""
        with self._lock:
            self._active_topic = _fold(active_topic)
            self._protected_ids = {rid for rid in protected_ids if rid}

    def was_evicted(self, item_id: str) -> bool:
        with self._lock:
            return item_id in self._evicted_ids

    def by_id(self, item_id: str) -> ResearchItem | None:
        if not item_id:
            return None
        with self._lock:
            return self._by_id.get(item_id)

    def get_by_ids(self, item_ids: Iterable[str], *, touch: bool = True) -> list[ResearchItem]:
        """Return matching items in chronological order, ignoring unknown IDs."""
        wanted = {item_id for item_id in item_ids if isinstance(item_id, str) and item_id}
        if not wanted:
            return []
        with self._lock:
            now = time.monotonic()
            found: list[ResearchItem] = []
            for idx, item in enumerate(self._items):
                if item.id in wanted:
                    if touch:
                        updated = replace(item, last_accessed=now)
                        self._items[idx] = updated
                        self._by_id[item.id] = updated
                        found.append(updated)
                    else:
                        found.append(item)
            return found

    def touch(self, item_ids: Iterable[str]) -> None:
        wanted = {item_id for item_id in item_ids if item_id}
        if not wanted:
            return
        with self._lock:
            now = time.monotonic()
            for idx, item in enumerate(self._items):
                if item.id in wanted:
                    updated = replace(item, last_accessed=now)
                    self._items[idx] = updated
                    self._by_id[item.id] = updated

    def mark_related(self, source_id: str, target_id: str) -> None:
        if not source_id or not target_id or source_id == target_id:
            return
        with self._lock:
            if source_id not in self._by_id or target_id not in self._by_id:
                return
            for idx, item in enumerate(self._items):
                if item.id == source_id and target_id not in item.related_ids:
                    updated = replace(item, related_ids=(*item.related_ids, target_id)[-10:])
                    self._content_bytes += _item_content_bytes(updated) - _item_content_bytes(item)
                    self._items[idx] = updated
                    self._by_id[item.id] = updated
                elif item.id == target_id and source_id not in item.related_ids:
                    updated = replace(item, related_ids=(*item.related_ids, source_id)[-10:])
                    self._content_bytes += _item_content_bytes(updated) - _item_content_bytes(item)
                    self._items[idx] = updated
                    self._by_id[item.id] = updated

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._by_id.clear()
            self._entity_index.clear()
            self._evicted_ids.clear()
            self._protected_ids.clear()
            self._active_topic = ""
            self._content_bytes = 0
            # Never reset _next_id / _next_order? Full session clear resets cleanly.
            self._next_id = 1
            self._next_order = 1

    def _index_item_locked(self, item: ResearchItem) -> None:
        for tok in _entity_tokens(item):
            bucket = self._entity_index.get(tok)
            if bucket is None:
                self._entity_index[tok] = {item.id}
            else:
                bucket.add(item.id)

    def _unindex_item_locked(self, item: ResearchItem) -> None:
        for tok in _entity_tokens(item):
            bucket = self._entity_index.get(tok)
            if bucket is not None:
                bucket.discard(item.id)
                if not bucket:
                    del self._entity_index[tok]

    def _remove_item_locked(self, item: ResearchItem) -> None:
        self._items = [it for it in self._items if it.id != item.id]
        self._by_id.pop(item.id, None)
        self._unindex_item_locked(item)
        self._content_bytes = max(0, self._content_bytes - _item_content_bytes(item))
        self._evicted_ids.add(item.id)

    def _prune_related_locked(self, removed_id: str) -> None:
        for idx, item in enumerate(self._items):
            if removed_id in item.related_ids:
                updated = replace(item, related_ids=tuple(r for r in item.related_ids if r != removed_id))
                self._content_bytes += _item_content_bytes(updated) - _item_content_bytes(item)
                self._items[idx] = updated
                self._by_id[item.id] = updated

    def _evict_one_locked(self, protected: set[str], active_topic: str) -> str | None:
        if not self._items:
            return None
        # Count normalized queries to spot older duplicates.
        query_counts: dict[str, int] = {}
        for item in self._items:
            key = _fold(item.query)
            query_counts[key] = query_counts.get(key, 0) + 1

        def score(idx: int, item: ResearchItem) -> tuple[int, int, float, int]:
            is_protected = 1 if item.id in protected else 0
            matches_topic = 1 if active_topic and item.topic and _fold(item.topic) == active_topic else 0
            is_dup = 1 if query_counts.get(_fold(item.query), 0) > 1 and idx < len(self._items) - 1 else 0
            # Lower tuple = evicted first: unprotected, not duplicate-safe? Wait:
            # evict duplicates sooner when unprotected and not matching active topic.
            return (is_protected, matches_topic, -is_dup * 1e9 + item.last_accessed, item.order)

        victim_idx = min(range(len(self._items)), key=lambda i: score(i, self._items[i]))
        victim = self._items[victim_idx]
        self._remove_item_locked(victim)
        self._prune_related_locked(victim.id)
        return victim.id

    def add(
        self,
        query: str,
        answer: str,
        sources: Iterable[Source],
        *,
        resolved_query: str = "",
        topic: str = "",
        entities: Iterable[str] = (),
        partial: bool = False,
        related_ids: Iterable[str] = (),
        created_at: float | None = None,
        protected_ids: Iterable[str] = (),
    ) -> str:
        limits = self.limits
        cleaned_query = " ".join(query.split())[: limits.max_query_chars]
        cleaned_answer = answer.strip()
        if not cleaned_query or not cleaned_answer or cleaned_answer == "NEED_REGION":
            return ""
        if len(cleaned_answer) > limits.max_answer_chars:
            cleaned_answer = _truncated(cleaned_answer[: limits.max_answer_chars - 1])
        links = tuple(
            (title[: limits.max_source_title_chars], url)
            for title, url in islice(sources, limits.max_sources_per_item)
        )
        cleaned_entities = tuple(
            dict.fromkeys(" ".join(str(e).split())[:80] for e in entities if str(e).strip())
        )[:8]
        cleaned_resolved = " ".join(resolved_query.split())[: limits.max_query_chars]
        cleaned_topic = " ".join(topic.split())[:120]
        now_mono = time.monotonic()
        now_wall = time.time() if created_at is None else float(created_at)

        with self._lock:
            item_id = f"research_{self._next_id:02d}"
            order = self._next_order
            self._next_id += 1
            self._next_order += 1
            valid_rel = tuple(rid for rid in related_ids if rid in self._by_id)[:10]
            item = ResearchItem(
                query=cleaned_query,
                answer=cleaned_answer,
                sources=links,
                id=item_id,
                resolved_query=cleaned_resolved,
                topic=cleaned_topic,
                entities=cleaned_entities,
                created_at=now_wall,
                order=order,
                last_accessed=now_mono,
                partial=bool(partial),
                related_ids=valid_rel,
            )
            new_size = _item_content_bytes(item)
            protected = self._protected_ids | {rid for rid in protected_ids if rid}

            while (
                len(self._items) >= limits.max_items
                or (self._items and self._content_bytes + new_size > limits.max_content_bytes)
            ):
                evicted = self._evict_one_locked(protected, self._active_topic)
                if evicted is None:
                    break

            self._items.append(item)
            self._by_id[item.id] = item
            self._index_item_locked(item)
            self._content_bytes += new_size
            return item_id

    def remove_by_id(self, item_id: str) -> ResearchItem | None:
        with self._lock:
            item = self._by_id.get(item_id)
            if item is None:
                return None
            self._remove_item_locked(item)
            self._prune_related_locked(item_id)
            return item

    def remove_last(self) -> ResearchItem | None:
        with self._lock:
            if not self._items:
                return None
            victim = self._items[-1]
            self._remove_item_locked(victim)
            self._prune_related_locked(victim.id)
            return victim

    def remove_matching(self, term: str) -> list[ResearchItem]:
        folded = _fold(term)
        if not folded:
            return []
        tokens = _TOKEN_RE.findall(folded)
        with self._lock:
            removed: list[ResearchItem] = []
            for item in list(self._items):
                haystack = _fold(" ".join([item.topic, item.query, item.resolved_query, *item.entities]))
                if folded in haystack or (tokens and all(t in haystack for t in tokens)):
                    self._remove_item_locked(item)
                    self._prune_related_locked(item.id)
                    removed.append(item)
            return removed

    def candidate_ids_for_tokens(self, tokens: Iterable[str]) -> set[str]:
        """Fast inverted-index lookup for local retrieval."""
        with self._lock:
            found: set[str] = set()
            for tok in tokens:
                bucket = self._entity_index.get(tok)
                if bucket:
                    found.update(bucket)
            return found

    def evidence(
        self,
        items: Iterable[ResearchItem],
        *,
        token_budget: int | None = None,
        complex_compare: bool = False,
        max_ctx_tokens: int | None = None,
        reserved_tokens: int | None = None,
    ) -> tuple[str, list[Source]]:
        """Assemble bounded, deduplicated, citation-renumbered evidence block."""
        limits = self.limits
        selected = tuple(list(items)[-limits.max_retrieved_items :])
        if not selected:
            return "", []

        ctx = max_ctx_tokens or limits.default_num_ctx
        reserved = reserved_tokens if reserved_tokens is not None else limits.reserved_ctx_tokens
        available_tokens = max(256, ctx - reserved)
        base_budget = token_budget if token_budget is not None else (
            limits.compare_token_budget if complex_compare and len(selected) >= 2 else limits.evidence_token_budget
        )
        effective_tokens = min(base_budget, available_tokens)
        byte_budget = max(512, int(effective_tokens * limits.chars_per_token))

        sources: list[Source] = []
        indexes: dict[str, int] = {}
        headers: list[str] = []
        answers: list[bytes] = []
        for position, item in enumerate(selected, 1):
            refs: dict[str, int] = {}
            for local, (title, url) in enumerate(item.sources[: limits.max_sources_per_item], 1):
                if url not in indexes:
                    sources.append((title, url))
                    indexes[url] = len(sources)
                refs[str(local)] = indexes[url]
            query_label = _clip(
                _CITATION.sub("", item.query).encode("utf-8"),
                byte_budget // (3 * len(selected)),
            )
            stamp = _format_timestamp(item.created_at)
            stamp_part = f" ({stamp})" if stamp else ""
            header = f"Pesquisa {position} — {query_label}{stamp_part}\n"
            if refs:
                labels = " ".join(f"[{n}]" for n in dict.fromkeys(refs.values()))
                header += f"Fontes da pesquisa: {labels}\n"
            headers.append(header)
            answers.append(_renumber(item.answer, refs).encode("utf-8"))

        budget = byte_budget - len("\n\n".join(headers).encode("utf-8"))
        # Short answers free up space for the rest, preserving the caller's order.
        shortest_first = sorted(range(len(answers)), key=lambda i: len(answers[i]))
        for processed, index in enumerate(shortest_first):
            share = max(0, budget // (len(answers) - processed))
            excerpt = _clip(answers[index], share)
            budget -= len(excerpt.encode("utf-8"))
            headers[index] += excerpt
        return "\n\n".join(headers), sources
