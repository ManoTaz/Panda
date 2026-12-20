"""Validated local notes and recipes with no model-controlled paths or Markdown."""

from __future__ import annotations

import html
import re
import stat
from datetime import datetime
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints


def _line(value: str) -> str:
    value = " ".join(value.split())
    if not any(c.isalnum() for c in value) or value.upper() == "NEED_REGION":
        raise ValueError("O conteúdo do documento está incompleto.")
    if re.search(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", value):
        raise ValueError("Caractere de controle inválido no documento.")
    return value


Item = Annotated[str, StringConstraints(min_length=1, max_length=1200), AfterValidator(_line)]


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: Annotated[str, StringConstraints(min_length=1, max_length=160), AfterValidator(_line)]
    summary: Annotated[str, StringConstraints(min_length=1, max_length=6000), AfterValidator(_line)]
    ingredients: list[Item] = Field(default_factory=list, max_length=80)
    steps: list[Item] = Field(default_factory=list, max_length=60)
    notes: list[Item] = Field(default_factory=list, max_length=30)


def _plain(value: str) -> str:
    # Disable Markdown syntax, GFM autolinks, and embedded HTML in untrusted prose.
    escaped = html.escape(value, quote=False)
    return re.sub(r"[\\`*_\[\]#!|~@:]|(?i:(?<=www)\.)|^-",
                  lambda m: f"&#{ord(m[0])};", escaped)


def _source(title: str, url: str) -> str:
    if len(url) > 2048 or re.search(r'[\s<>"\\\x00-\x1f\x7f]', url):
        raise ValueError("Endereço de fonte inválido.")
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        raise ValueError("Endereço de fonte inválido.") from None
    if parsed.scheme not in {"http", "https"} or not parsed.host or parsed.userinfo:
        raise ValueError("Use fontes HTTP ou HTTPS sem credenciais.")
    label = _plain(_line(title[:300])) if title.strip() else _plain(parsed.host)
    return f"{label} — <{html.escape(str(parsed), quote=False)}>"


def _reject_link(path: Path) -> None:
    attrs = path.lstat()
    if stat.S_ISLNK(attrs.st_mode) or (
        getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("O cofre e Documentos não podem ser links ou junções.")


def save_document(vault: Path, draft: Draft, sources: list[tuple[str, str]],
                  *, recipe: bool = False) -> Path:
    """Write one UTF-8 document, preserving all earlier versions."""
    draft = Draft.model_validate(draft.model_dump())
    if recipe and not (draft.ingredients and draft.steps):
        raise ValueError("A receita precisa de ingredientes e modo de preparo.")
    lines = [f"# {_plain(draft.title)}", "", "## Resumo", "", _plain(draft.summary)]
    for heading, items, numbered in (
        ("Ingredientes", draft.ingredients, False),
        ("Modo de preparo" if recipe else "Passos", draft.steps, True),
        ("Observações", draft.notes, False),
    ):
        if items:
            lines.extend(["", f"## {heading}", ""])
            for i, item in enumerate(items, 1):
                prefix = f"{i}." if numbered else "-"
                lines.append(f"{prefix} {_plain(item)}")
    if sources:
        lines.extend(["", "## Fontes", ""])
        for i, (title, url) in enumerate(sources, 1):
            lines.append(f"{i}. {_source(title, url)}")
    content = "\n".join(lines) + "\n"

    _reject_link(vault)
    root = vault.resolve(strict=True)
    folder = root / "Documentos"
    folder.mkdir(exist_ok=True)
    _reject_link(folder)
    if folder.resolve(strict=True) != folder:
        raise ValueError("Pasta de documentos inválida.")
    kind = "Receita" if recipe else "Documento"
    target = folder / f"{kind}-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:12]}.md"
    with target.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
    if target.read_bytes() != content.encode("utf-8"):
        raise OSError("Não consegui verificar o documento salvo.")
    return target
