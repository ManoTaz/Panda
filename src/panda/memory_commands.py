"""Natural Portuguese commands to manage temporary in-RAM research memory.

Strictly scoped to ephemeral research memory only. Never deletes vault documents,
permanent memories, authorized SQLite history, user settings, or other sessions.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

MemoryAction = Literal[
    "forget_all",
    "forget_last",
    "forget_topic",
    "forget_ambiguous",
    "list_topics",
    "list_recent",
    "resume_first",
    "resume_topic",
    "show_sources",
]

_PREFIX_RE = re.compile(r"^(?:(?:ei|ok) )?panda[ ,]+(?:por favor[ ,]+)?", re.I)

_FORGET_ALL_RE = re.compile(
    r"^(?:esquec[ae]|apag[ae]|limp[ae]|delet[ae]|remov[ae])\s+"
    r"(?:tudo(?: (?:o )?que (?:pesquisamos|eu pesquisei|a gente pesquisou)(?: ate agora)?)?|"
    r"todas as pesquisas(?: temporarias)?(?: ate agora)?|"
    r"a memoria (?:de pesquisas|temporaria)|os resultados anteriores)$",
    re.I,
)

_FORGET_LAST_RE = re.compile(
    r"^(?:esquec[ae]|apag[ae]|limp[ae]|remov[ae])\s+a\s+ultima\s+pesquisa$",
    re.I,
)

_FORGET_TOPIC_RE = re.compile(
    r"^(?:esquec[ae]|apag[ae]|remov[ae])\s+(?:as? pesquisas?|o que pesquisamos|tudo)\s+"
    r"(?:sobre|de|do|da|dos|das)\s+(.+)$",
    re.I,
)

_FORGET_AMBIGUOUS_RE = re.compile(
    r"^(?:esquec[ae]|apag[ae]|remov[ae])\s+(?:isso|essa|esse|aquela|aquele|a pesquisa|o assunto)$",
    re.I,
)

_LIST_TOPICS_RE = re.compile(
    r"^(?:quais(?: foram)?(?: os)? (?:assuntos|temas)(?: que)? (?:pesquisamos|conversamos|falamos)(?: ate agora)?|"
    r"o que (?:a gente )?pesquisou(?: ate agora)?|o que pesquisamos(?: ate agora)?)$",
    re.I,
)

_LIST_RECENT_RE = re.compile(
    r"^(?:quais foram as ultimas pesquisas|lista(?:r)? (?:as )?(?:ultimas )?pesquisas|"
    r"mostr[ae] (?:as )?(?:ultimas )?pesquisas|historico de pesquisas)$",
    re.I,
)

_RESUME_FIRST_RE = re.compile(
    r"^(?:retom[ae]|volt[ae] (?:para|na|no|a)|reabr[ae]|mostr[ae])\s+a\s+primeira\s+pesquisa$",
    re.I,
)

_RESUME_TOPIC_RE = re.compile(
    r"^(?:volt[ae]|retom[ae])\s+(?:naquel[ea]|no|na|ao|para o|para a)?\s*"
    r"(?:assunto|tema|pesquisa)?\s*(?:sobre|de|do|da|dos|das)?\s*(.{2,80})$",
    re.I,
)

_SHOW_SOURCES_RE = re.compile(
    r"^(?:quais (?:foram |sao )?as fontes|mostr[ae] as fontes|e as fontes)"
    r"(?:\s+(?:daquel[ea]|dess[ea]|d[oa])\s+(?:pesquisa|resposta)(?:\s+(?:sobre|de|do|da)\s+(.+))?)?$",
    re.I,
)


@dataclass(frozen=True, slots=True)
class MemoryCommand:
    action: MemoryAction
    target: str = ""


def _fold(text: str) -> str:
    lowered = unicodedata.normalize("NFD", " ".join(text.split()).casefold())
    return "".join(ch for ch in lowered if not unicodedata.combining(ch))


def parse_memory_command(text: str) -> MemoryCommand | None:
    """Parse a natural Portuguese command targeting ephemeral research memory."""
    cleaned = _PREFIX_RE.sub("", " ".join(text.split())).strip(" ?!.,;")
    if not cleaned or len(cleaned) > 160:
        return None
    cleaned = re.sub(r",?\s*por favor$", "", cleaned, flags=re.I).strip()
    folded = _fold(cleaned)

    if _FORGET_ALL_RE.fullmatch(folded):
        return MemoryCommand("forget_all")
    if _FORGET_LAST_RE.fullmatch(folded):
        return MemoryCommand("forget_last")
    if _FORGET_AMBIGUOUS_RE.fullmatch(folded):
        return MemoryCommand("forget_ambiguous")
    match = _FORGET_TOPIC_RE.fullmatch(folded)
    if match:
        target = match.group(1).strip(" ?!.,;")
        if target:
            return MemoryCommand("forget_topic", target)
    if _LIST_TOPICS_RE.fullmatch(folded):
        return MemoryCommand("list_topics")
    if _LIST_RECENT_RE.fullmatch(folded):
        return MemoryCommand("list_recent")
    if _RESUME_FIRST_RE.fullmatch(folded):
        return MemoryCommand("resume_first")
    match = _SHOW_SOURCES_RE.fullmatch(folded)
    if match:
        return MemoryCommand("show_sources", (match.group(1) or "").strip())
    match = _RESUME_TOPIC_RE.fullmatch(folded)
    if match:
        target = re.sub(r"^(?:o|a|os|as)\s+", "", match.group(1).strip(" ?!.,;"))
        # Avoid intercepting unrelated verbs like "volta para o início".
        if target and not re.match(r"^(?:inicio|menu|tela|janela|casa|comeco)\b", target):
            return MemoryCommand("resume_topic", target)
    return None
