"""Bounded, in-memory research notes for one active call.

Treat evidence as untrusted text. Only pass it to the tool-free answer path.
The owner clears this store when a call ends.
"""

import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from threading import Lock


Source = tuple[str, str]
_MAX_ITEMS = 5
_MAX_ANSWER = 1500
_MAX_SOURCES = 5
# Conservative one byte per token, without requiring a model-specific tokenizer.
_MAX_BYTES = 2048
_CITATION = re.compile(r"\[([\d, ]+)\]")


@dataclass(frozen=True, slots=True)
class ResearchItem:
    query: str
    answer: str
    sources: tuple[Source, ...]


def _truncated(prefix: str) -> str:
    # A fragment such as "R$ 2.5…" could mislead a price comparison.
    prefix = re.sub(r"\[[\d, ]*$", "", prefix)
    prefix = re.sub(r"(?<![\d.,])(?:R\$\s*)?\d[\d.,]*$", "", prefix)
    return prefix.rstrip() + "…"


def _clip(data: bytes, budget: int) -> str:
    if len(data) <= budget:
        return data.decode()
    prefix = data[:budget - 3].decode(errors="ignore")
    return _truncated(prefix)


def _renumber(text: str, refs: dict[str, int]) -> str:
    def replace(match: re.Match) -> str:
        numbers = re.findall(r"\d+", match[1])
        # Drop unknown local references, which might match another item's source.
        mapped = dict.fromkeys(str(refs[n]) for n in numbers if n in refs)
        return "[" + ", ".join(mapped) + "]" if mapped else ""

    return _CITATION.sub(replace, text)


class ResearchMemory:
    def __init__(self) -> None:
        self._items: deque[ResearchItem] = deque(maxlen=_MAX_ITEMS)
        self._lock = Lock()

    @property
    def items(self) -> tuple[ResearchItem, ...]:
        with self._lock:
            return tuple(self._items)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def add(self, query: str, answer: str, sources: Iterable[Source]) -> None:
        query = " ".join(query.split())[:350]
        answer = answer.strip()
        if not query or not answer or answer == "NEED_REGION":
            return
        if len(answer) > _MAX_ANSWER:
            answer = _truncated(answer[:_MAX_ANSWER - 1])
        # Keep the original local numbering until the subset for a reply is known.
        links = tuple((title[:140], url) for title, url in islice(sources, _MAX_SOURCES))
        with self._lock:
            self._items.append(ResearchItem(query, answer, links))

    @staticmethod
    def evidence(items: Iterable[ResearchItem]) -> tuple[str, list[Source]]:
        selected = tuple(deque(items, maxlen=_MAX_ITEMS))
        if not selected:
            return "", []
        sources: list[Source] = []
        indexes: dict[str, int] = {}
        headers, answers = [], []
        for position, item in enumerate(selected, 1):
            refs = {}
            for local, (title, url) in enumerate(item.sources[:_MAX_SOURCES], 1):
                if url not in indexes:
                    sources.append((title, url))
                    indexes[url] = len(sources)
                refs[str(local)] = indexes[url]
            query = _clip(_CITATION.sub("", item.query).encode(), _MAX_BYTES // (3 * len(selected)))
            header = f"Pesquisa {position} — {query}\n"
            if refs:
                labels = " ".join(f"[{n}]" for n in dict.fromkeys(refs.values()))
                header += f"Fontes da pesquisa: {labels}\n"
            headers.append(header)
            answers.append(_renumber(item.answer, refs).encode())

        budget = _MAX_BYTES - len("\n\n".join(headers).encode())
        # Short answers free up space for the rest, preserving the caller's order.
        shortest_first = sorted(range(len(answers)), key=lambda i: len(answers[i]))
        for processed, index in enumerate(shortest_first):
            excerpt = _clip(answers[index], budget // (len(answers) - processed))
            budget -= len(excerpt.encode())
            headers[index] += excerpt
        return "\n\n".join(headers), sources
