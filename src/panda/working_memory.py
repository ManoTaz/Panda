"""Ephemeral, in-RAM semantic working memory for one active call.

Stores only user-derived conversational state: topics, objectives, entity names,
aliases, attributes, turn summaries, pending semantic clarifications, relations,
and evidence IDs. Untrusted external text (web snippets, OCR, documents) must
never be stored here.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

_MAX_ENTITIES = 10
_MAX_SECONDARY_TOPICS = 5
_MAX_PREVIOUS_ENTITIES = 8
_MAX_ATTRIBUTES = 12
_MAX_TURNS = 6
_MAX_RELATIONS = 12
_CLARIFICATION_TTL_S = 180.0


def _fold(text: str) -> str:
    lowered = unicodedata.normalize("NFD", " ".join(text.split()).casefold())
    return "".join(ch for ch in lowered if not unicodedata.combining(ch))


def _clean_list(values: Iterable[str], *, limit: int, max_len: int = 80) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        item = " ".join(str(raw).split())[:max_len]
        if not item:
            continue
        key = _fold(item)
        if key not in seen:
            seen.add(key)
            result.append(item)
            if len(result) >= limit:
                break
    return result


# Domain-agnostic patterns to infer a lightweight objective/entity from user queries.
_OBJECTIVE_PATTERNS: tuple[tuple[re.Pattern[str], str, tuple[str, ...]], ...] = (
    (
        re.compile(
            r"^(?:quais (?:s[aã]o )?(?:as )?)?(especifica[çc][oõ]es(?: t[eé]cnicas)?|ficha t[eé]cnica|configura[çc][oõ]es|hardware)"
            r"\s+(?:do|da|de|dos|das)\s+(.+)$",
            re.I,
        ),
        "Pesquisar especificações",
        ("especificações",),
    ),
    (
        re.compile(
            r"^(?:qual (?:[eé] )?(?:o )?(?:pre[çc]o|valor)(?: m[eé]dio)?|quanto custa(?: um| uma| o| a)?)"
            r"\s+(?:do|da|de|dos|das)?\s*(.+)$",
            re.I,
        ),
        "Pesquisar preço",
        ("preço",),
    ),
    (
        re.compile(
            r"^(?:(?:as )?(?:[uú]ltimas )?not[ií]cias|novidades)\s+(?:sobre|do|da|de|dos|das)\s+(.+)$",
            re.I,
        ),
        "Pesquisar notícias",
        ("notícias",),
    ),
    (
        re.compile(
            r"^(?:quem (?:[eé]|foi)|biografia de|hist[oó]ria (?:do|da|de|dos|das))\s+(.+)$",
            re.I,
        ),
        "Pesquisar informações",
        ("história",),
    ),
    (
        re.compile(r"^(?:receita (?:do|da|de)|como fazer|como preparar)\s+(.+)$", re.I),
        "Pesquisar receita",
        ("receita",),
    ),
    (
        re.compile(r"^(?:vantagens e desvantagens|pr[oó]s e contras|an[aá]lise|review)\s+(?:do|da|de|dos|das)\s+(.+)$", re.I),
        "Analisar vantagens e desvantagens",
        ("prós e contras",),
    ),
    (
        re.compile(r"^(?:pesquis[ae]r?|busqu[ae]|procur[ae]|me fal[ae]|fal[ae]|expliqu[ae])\s+(?:sobre\s+)?(.+)$", re.I),
        "Pesquisar informações",
        (),
    ),
)

_LEAD_STRIP = re.compile(r"^(?:(?:ei|ok) )?panda[ ,]+", re.I)


def extract_query_metadata(query: str) -> tuple[str, str, list[str]]:
    """Heuristically extract (objective, entity, attributes) from a user query."""
    cleaned = _LEAD_STRIP.sub("", " ".join(query.split())).strip(" ?!.,;")
    if not cleaned:
        return "", "", []
    for pattern, objective, attrs in _OBJECTIVE_PATTERNS:
        match = pattern.match(cleaned)
        if match:
            entity = match.group(match.lastindex or 1).strip(" ?!.,;")
            entity = re.sub(r"^(?:sobre|o|a|os|as|um|uma)\s+", "", entity, flags=re.I).strip()
            entity = re.sub(r"\s+(?:por favor|pra mim|para mim)$", "", entity, flags=re.I).strip()
            return objective, entity[:80], list(attrs)
    # Fallback: treat short queries as the entity itself.
    if len(cleaned.split()) <= 6:
        return "Pesquisar informações", cleaned[:80], []
    return "Pesquisar informações", "", []


@dataclass(frozen=True, slots=True)
class EntityRecord:
    name: str
    aliases: tuple[str, ...] = ()
    research_ids: tuple[str, ...] = ()
    attributes: tuple[str, ...] = ()

    def matches(self, candidate: str) -> bool:
        key = _fold(candidate)
        if not key:
            return False
        return key == _fold(self.name) or any(key == _fold(alias) for alias in self.aliases)


@dataclass(frozen=True, slots=True)
class TurnSummary:
    user_text: str
    intent: str = ""
    resolved_request: str = ""
    entities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PendingSemanticClarification:
    question: str
    original_request: str
    objective: str = ""
    intent: str = "search"
    options: tuple[str, ...] = ()
    entities: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    created_at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True, slots=True)
class ResearchRelation:
    source_id: str
    target_id: str
    relation: str


class WorkingMemory:
    """Thread-safe, bounded semantic state for one active call."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._topic: str = ""
        self._secondary_topics: list[str] = []
        self._objective: str = ""
        self._entities: list[EntityRecord] = []
        self._last_entity: str = ""
        self._previous_entities: list[str] = []
        self._attributes: list[str] = []
        self._recent_turns: deque[TurnSummary] = deque(maxlen=_MAX_TURNS)
        self._pending_clarification: PendingSemanticClarification | None = None
        self._relations: list[ResearchRelation] = []

    def clear(self) -> None:
        with self._lock:
            self._topic = ""
            self._secondary_topics.clear()
            self._objective = ""
            self._entities.clear()
            self._last_entity = ""
            self._previous_entities.clear()
            self._attributes.clear()
            self._recent_turns.clear()
            self._pending_clarification = None
            self._relations.clear()

    def has_context(self) -> bool:
        with self._lock:
            self._expire_clarification_locked()
            return bool(
                self._topic
                or self._entities
                or self._recent_turns
                or self._pending_clarification is not None
            )

    @property
    def topic(self) -> str:
        with self._lock:
            return self._topic

    @property
    def objective(self) -> str:
        with self._lock:
            return self._objective

    @property
    def last_entity(self) -> str:
        with self._lock:
            return self._last_entity

    @property
    def entities(self) -> tuple[EntityRecord, ...]:
        with self._lock:
            return tuple(self._entities)

    @property
    def attributes(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._attributes)

    def _expire_clarification_locked(self) -> None:
        if (
            self._pending_clarification is not None
            and time.monotonic() - self._pending_clarification.created_at > _CLARIFICATION_TTL_S
        ):
            self._pending_clarification = None

    def peek_clarification(self) -> PendingSemanticClarification | None:
        with self._lock:
            self._expire_clarification_locked()
            return self._pending_clarification

    def pop_clarification(self) -> PendingSemanticClarification | None:
        with self._lock:
            self._expire_clarification_locked()
            pending = self._pending_clarification
            self._pending_clarification = None
            return pending

    def set_clarification(
        self,
        question: str,
        *,
        original_request: str,
        objective: str = "",
        intent: str = "search",
        options: Iterable[str] = (),
        entities: Iterable[str] = (),
        evidence_ids: Iterable[str] = (),
    ) -> None:
        cleaned_question = " ".join(question.split())[:240]
        if not cleaned_question:
            return
        with self._lock:
            self._pending_clarification = PendingSemanticClarification(
                question=cleaned_question,
                original_request=" ".join(original_request.split())[:350],
                objective=" ".join((objective or self._objective).split())[:160],
                intent=intent or "search",
                options=tuple(_clean_list(options, limit=4, max_len=80)),
                entities=tuple(_clean_list(entities, limit=6, max_len=80)),
                evidence_ids=tuple(_clean_list(evidence_ids, limit=5, max_len=32)),
            )

    def _set_topic_locked(self, topic: str) -> None:
        cleaned = " ".join(topic.split())[:120]
        if not cleaned:
            return
        if self._topic and _fold(self._topic) != _fold(cleaned):
            existing_secondary = [t for t in self._secondary_topics if _fold(t) != _fold(self._topic) and _fold(t) != _fold(cleaned)]
            self._secondary_topics = [self._topic, *existing_secondary][:_MAX_SECONDARY_TOPICS]
        self._topic = cleaned

    def _upsert_entity_locked(
        self,
        name: str,
        *,
        aliases: Iterable[str] = (),
        research_id: str = "",
        attributes: Iterable[str] = (),
        make_last: bool = True,
    ) -> None:
        cleaned = " ".join(name.split())[:80]
        if not cleaned:
            return
        idx = next((i for i, rec in enumerate(self._entities) if rec.matches(cleaned)), None)
        if idx is not None:
            rec = self._entities.pop(idx)
            merged_aliases = _clean_list([*rec.aliases, *aliases], limit=6, max_len=60)
            merged_ids = list(rec.research_ids)
            if research_id and research_id not in merged_ids:
                merged_ids.append(research_id)
            merged_attrs = _clean_list([*rec.attributes, *attributes], limit=8, max_len=60)
            updated = EntityRecord(
                name=rec.name,
                aliases=tuple(merged_aliases),
                research_ids=tuple(merged_ids),
                attributes=tuple(merged_attrs),
            )
            canonical_name = rec.name
        else:
            updated = EntityRecord(
                name=cleaned,
                aliases=tuple(_clean_list(aliases, limit=6, max_len=60)),
                research_ids=(research_id,) if research_id else (),
                attributes=tuple(_clean_list(attributes, limit=8, max_len=60)),
            )
            canonical_name = cleaned
        self._entities.append(updated)
        if len(self._entities) > _MAX_ENTITIES:
            self._entities = self._entities[-_MAX_ENTITIES:]
        if make_last:
            if self._last_entity and _fold(self._last_entity) != _fold(canonical_name):
                prev = [e for e in self._previous_entities if _fold(e) != _fold(self._last_entity) and _fold(e) != _fold(canonical_name)]
                self._previous_entities = [self._last_entity, *prev][:_MAX_PREVIOUS_ENTITIES]
            self._last_entity = canonical_name

    def record_research(
        self,
        query: str,
        research_id: str,
        *,
        topic: str = "",
        objective: str = "",
        entities: Iterable[str] = (),
        aliases: dict[str, Iterable[str]] | None = None,
        attributes: Iterable[str] = (),
    ) -> None:
        """Record metadata from a user-initiated research query (never web prose)."""
        cleaned_query = " ".join(query.split())[:350]
        if not cleaned_query or not research_id:
            return
        inferred_obj, inferred_entity, inferred_attrs = extract_query_metadata(cleaned_query)
        eff_objective = " ".join((objective or inferred_obj).split())[:160]
        eff_entities = _clean_list([*entities, *([inferred_entity] if inferred_entity else [])], limit=4, max_len=80)
        eff_attrs = _clean_list([*attributes, *inferred_attrs], limit=8, max_len=60)
        alias_map = {_fold(k): list(v) for k, v in (aliases or {}).items()}
        with self._lock:
            if topic:
                self._set_topic_locked(topic)
            if eff_objective:
                self._objective = eff_objective
            if eff_attrs:
                self._attributes = _clean_list([*self._attributes, *eff_attrs], limit=_MAX_ATTRIBUTES, max_len=60)
            for entity_name in eff_entities:
                self._upsert_entity_locked(
                    entity_name,
                    aliases=alias_map.get(_fold(entity_name), ()),
                    research_id=research_id,
                    attributes=eff_attrs,
                    make_last=True,
                )
            self._recent_turns.append(
                TurnSummary(
                    user_text=cleaned_query,
                    intent="search",
                    resolved_request=cleaned_query,
                    entities=tuple(eff_entities),
                )
            )

    def record_turn(
        self,
        user_text: str,
        *,
        intent: str = "",
        resolved_request: str = "",
        entities: Iterable[str] = (),
        aliases: dict[str, Iterable[str]] | None = None,
        topic: str = "",
        objective: str = "",
        attributes: Iterable[str] = (),
    ) -> None:
        cleaned = " ".join(user_text.split())[:350]
        if not cleaned:
            return
        eff_entities = _clean_list(entities, limit=6, max_len=80)
        eff_attrs = _clean_list(attributes, limit=8, max_len=60)
        alias_map = {_fold(k): list(v) for k, v in (aliases or {}).items()}
        with self._lock:
            if topic:
                self._set_topic_locked(topic)
            if objective:
                self._objective = " ".join(objective.split())[:160]
            if eff_attrs:
                self._attributes = _clean_list([*self._attributes, *eff_attrs], limit=_MAX_ATTRIBUTES, max_len=60)
            for entity_name in eff_entities:
                self._upsert_entity_locked(
                    entity_name,
                    aliases=alias_map.get(_fold(entity_name), ()),
                    attributes=eff_attrs,
                    make_last=True,
                )
            self._recent_turns.append(
                TurnSummary(
                    user_text=cleaned,
                    intent=intent[:32],
                    resolved_request=" ".join(resolved_request.split())[:350],
                    entities=tuple(eff_entities),
                )
            )

    def add_relation(self, source_id: str, target_id: str, relation: str) -> None:
        if not source_id or not target_id or source_id == target_id:
            return
        rel = " ".join(relation.split())[:40]
        if not rel:
            return
        with self._lock:
            entry = ResearchRelation(source_id, target_id, rel)
            if entry not in self._relations:
                self._relations.append(entry)
                if len(self._relations) > _MAX_RELATIONS:
                    self._relations = self._relations[-_MAX_RELATIONS:]

    def prune_research_ids(self, valid_ids: set[str]) -> None:
        with self._lock:
            self._entities = [
                EntityRecord(
                    name=rec.name,
                    aliases=rec.aliases,
                    research_ids=tuple(rid for rid in rec.research_ids if rid in valid_ids),
                    attributes=rec.attributes,
                )
                for rec in self._entities
            ]
            self._relations = [
                rel for rel in self._relations
                if rel.source_id in valid_ids and rel.target_id in valid_ids
            ]
            if (
                self._pending_clarification is not None
                and self._pending_clarification.evidence_ids
                and any(eid not in valid_ids for eid in self._pending_clarification.evidence_ids)
            ):
                self._pending_clarification = None

    def forget_research_ids(self, removed_ids: Iterable[str]) -> None:
        """Remove links, entities without remaining evidence, and pending clarifications."""
        gone = {rid for rid in removed_ids if rid}
        if not gone:
            return
        with self._lock:
            new_entities: list[EntityRecord] = []
            removed_names: set[str] = set()
            for rec in self._entities:
                kept = tuple(rid for rid in rec.research_ids if rid not in gone)
                if rec.research_ids and not kept:
                    removed_names.add(_fold(rec.name))
                    continue
                new_entities.append(
                    EntityRecord(
                        name=rec.name,
                        aliases=rec.aliases,
                        research_ids=kept,
                        attributes=rec.attributes,
                    )
                )
            self._entities = new_entities
            if self._last_entity and _fold(self._last_entity) in removed_names:
                self._last_entity = self._entities[-1].name if self._entities else ""
            self._previous_entities = [e for e in self._previous_entities if _fold(e) not in removed_names]
            self._relations = [
                rel for rel in self._relations
                if rel.source_id not in gone and rel.target_id not in gone
            ]
            if self._pending_clarification is not None:
                p = self._pending_clarification
                if any(eid in gone for eid in p.evidence_ids) or any(_fold(e) in removed_names for e in p.entities):
                    self._pending_clarification = None

    def entity_by_name(self, name: str) -> EntityRecord | None:
        with self._lock:
            for rec in self._entities:
                if rec.matches(name):
                    return rec
        return None

    def research_ids_for_entities(self, names: Iterable[str], valid_ids: set[str]) -> list[str]:
        found: list[str] = []
        with self._lock:
            for name in names:
                for rec in self._entities:
                    if rec.matches(name):
                        for rid in rec.research_ids:
                            if rid in valid_ids and rid not in found:
                                found.append(rid)
        return found

    def compact_context(
        self,
        *,
        valid_research_ids: set[str] | None = None,
        research_queries: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return a minimal JSON-serializable snapshot for semantic resolution.

        Contains only user-derived metadata and query labels — never untrusted web text.
        """
        with self._lock:
            self._expire_clarification_locked()
            entities = []
            for rec in self._entities[-_MAX_ENTITIES:]:
                ids = [
                    rid for rid in rec.research_ids
                    if valid_research_ids is None or rid in valid_research_ids
                ]
                entities.append({
                    "name": rec.name,
                    **({"aliases": list(rec.aliases)} if rec.aliases else {}),
                    **({"research_ids": ids} if ids else {}),
                    **({"attributes": list(rec.attributes)} if rec.attributes else {}),
                })
            payload: dict[str, Any] = {
                "topic": self._topic,
                "secondary_topics": self._secondary_topics[:3],
                "objective": self._objective,
                "entities": entities,
                "last_entity": self._last_entity,
                "previous_entities": self._previous_entities[:5],
                "attributes": self._attributes[:8],
                "recent_turns": [
                    {
                        "user": turn.user_text,
                        **({"intent": turn.intent} if turn.intent else {}),
                        **({"resolved": turn.resolved_request} if turn.resolved_request else {}),
                        **({"entities": list(turn.entities)} if turn.entities else {}),
                    }
                    for turn in list(self._recent_turns)[-4:]
                ],
            }
            if research_queries:
                payload["stored_researches"] = [
                    {"id": rid, "query": q}
                    for rid, q in research_queries.items()
                    if valid_research_ids is None or rid in valid_research_ids
                ]
            if self._pending_clarification is not None:
                p = self._pending_clarification
                payload["pending_clarification"] = {
                    "question": p.question,
                    "original_request": p.original_request,
                    "objective": p.objective,
                    "intent": p.intent,
                    "options": list(p.options),
                    "entities": list(p.entities),
                    "evidence_ids": list(p.evidence_ids),
                }
            if self._relations:
                payload["relations"] = [
                    {"from": r.source_id, "to": r.target_id, "relation": r.relation}
                    for r in self._relations[-4:]
                ]
            return payload
