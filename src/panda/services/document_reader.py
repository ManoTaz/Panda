"""Serviço somente leitura de documentos (PDF, Word .docx e Markdown/TXT) em pastas autorizadas.

Fase 3.2 — Segurança estrita:
- Apenas leitura dentro de `authorized_roots` (ex.: `conversation_roots` + pasta do cofre).
- Bloqueia path traversal (`..` e resolução fora das raízes autorizadas).
- Bloqueia arquivos maiores que 20 MB.
- Bloqueia nomes que indiquem credenciais (`.env`, `secret`, `token`, `password`, `credential`, `id_rsa`).
"""

from __future__ import annotations

import difflib
import importlib
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

MAX_DOCUMENT_BYTES = 20 * 1024 * 1024  # 20 MB
SUPPORTED_EXTENSIONS = frozenset({".md", ".txt", ".docx", ".pdf"})

_CREDENTIAL_MARKERS = (
    ".env",
    "secret",
    "token",
    "password",
    "credential",
    "id_rsa",
)

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass(frozen=True)
class DocumentSection:
    """Trecho com localização citável (página de PDF ou seção Markdown/parágrafo)."""

    label: str
    text: str


@dataclass(frozen=True)
class DocumentReadResult:
    """Resultado estruturado da leitura de um documento."""

    ok: bool
    message: str
    file_name: str = ""
    file_path: str = ""
    file_format: str = ""
    size_bytes: int = 0
    sections: list[DocumentSection] = field(default_factory=list)
    content: str = ""
    truncated: bool = False
    error_code: str | None = None


def _is_credential_name(name: str) -> bool:
    low = (name or "").casefold()
    return any(marker in low for marker in _CREDENTIAL_MARKERS)


def _is_within_roots(candidate: Path, roots: list[Path]) -> bool:
    resolved = candidate.resolve()
    for root in roots:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _normalize_roots(authorized_roots: Iterable[Path | str]) -> list[Path]:
    result: list[Path] = []
    seen: set[str] = set()
    for item in authorized_roots:
        if not item:
            continue
        try:
            resolved = Path(item).expanduser().resolve()
        except OSError:
            continue
        key = str(resolved).casefold()
        if key not in seen and resolved.exists() and resolved.is_dir():
            seen.add(key)
            result.append(resolved)
    return result


def _resolve_authorized_file(
    path_or_name: str,
    authorized_roots: Iterable[Path | str],
) -> tuple[Path | None, str | None, str | None]:
    """Resolve um arquivo dentro das pastas autorizadas.

    Retorna `(path, error_code, error_message)`.
    """
    raw = (path_or_name or "").strip().strip('"').strip("'")
    if not raw:
        return None, "invalid_path", "Informe o nome ou caminho do documento."

    # Bloqueia explicitamente segmentos de path traversal na entrada bruta.
    parts = re.split(r"[\\/]+", raw)
    if ".." in parts:
        return None, "path_traversal", "Acesso negado: caminho contém '..' (path traversal)."

    if _is_credential_name(Path(raw).name):
        return None, "credential_blocked", "Por segurança, arquivos com nome de credenciais são bloqueados."

    roots = _normalize_roots(authorized_roots)
    if not roots:
        return None, "no_authorized_roots", "Nenhuma pasta autorizada configurada para leitura de documentos."

    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            return None, "invalid_path", f"Caminho inválido: {exc}"
        if not _is_within_roots(resolved, roots):
            return None, "outside_authorized_roots", "Acesso negado: o arquivo está fora das pastas autorizadas."
        if _is_credential_name(resolved.name):
            return None, "credential_blocked", "Por segurança, arquivos com nome de credenciais são bloqueados."
        if not resolved.is_file():
            return None, "not_found", f"Arquivo não encontrado: {resolved.name}."
        return resolved, None, None

    # Busca por caminho relativo direto ou por nome parcial nas pastas autorizadas.
    needle = raw.casefold()
    matches: list[Path] = []
    for root in roots:
        direct = root / raw
        try:
            resolved_direct = direct.resolve()
            if _is_within_roots(resolved_direct, roots) and resolved_direct.is_file():
                if _is_credential_name(resolved_direct.name):
                    return None, "credential_blocked", "Por segurança, arquivos com nome de credenciais são bloqueados."
                return resolved_direct, None, None
        except OSError:
            pass

        try:
            for item in root.rglob("*"):
                try:
                    rel_depth = len(item.relative_to(root).parts)
                except ValueError:
                    continue
                if rel_depth > 4 or not item.is_file():
                    continue
                if item.suffix.casefold() not in SUPPORTED_EXTENSIONS:
                    continue
                if _is_credential_name(item.name):
                    continue
                if needle in item.name.casefold():
                    resolved_item = item.resolve()
                    if _is_within_roots(resolved_item, roots):
                        matches.append(resolved_item)
        except OSError:
            continue

    if not matches:
        return None, "not_found", f"Não encontrei o documento '{raw}' nas pastas autorizadas."
    # Prioriza match exato de nome.
    exact = [m for m in matches if m.name.casefold() == needle or m.stem.casefold() == needle]
    chosen = exact[0] if exact else matches[0]
    return chosen, None, None


def _extract_markdown_or_text(path: Path) -> list[DocumentSection]:
    raw_bytes = path.read_bytes()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1", errors="replace")

    sections: list[DocumentSection] = []
    current_label = "Início"
    buffer: list[str] = []

    for line in text.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.+)$", line.strip())
        if heading:
            if buffer:
                sections.append(DocumentSection(label=current_label, text="\n".join(buffer).strip()))
                buffer = []
            current_label = f"Seção: {heading.group(2).strip()}"
            buffer.append(line)
        else:
            buffer.append(line)

    if buffer:
        body = "\n".join(buffer).strip()
        if body:
            sections.append(DocumentSection(label=current_label, text=body))
    return sections


MAX_DOCX_XML_BYTES = 25 * 1024 * 1024


def _extract_docx(path: Path) -> list[DocumentSection]:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            try:
                info = zf.getinfo("word/document.xml")
            except KeyError as exc:
                raise ValueError("Arquivo .docx inválido (sem word/document.xml).") from exc
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise ValueError(
                    "document_too_large: Conteúdo XML do .docx excede o limite de 25 MB."
                )
            with zf.open(info, "r") as stream:
                xml_bytes = stream.read(MAX_DOCX_XML_BYTES + 1)
            if len(xml_bytes) > MAX_DOCX_XML_BYTES:
                raise ValueError(
                    "document_too_large: Conteúdo XML do .docx excede o limite de 25 MB."
                )
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Arquivo .docx corrompido: {exc}") from exc

    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for p_el in root.iter(f"{_W_NS}p"):
        runs = [t.text for t in p_el.iter(f"{_W_NS}t") if t.text]
        line = "".join(runs).strip()
        if line:
            paragraphs.append(line)
    full = "\n".join(paragraphs)
    if not full:
        return []
    return [DocumentSection(label="Documento Word", text=full)]


def _extract_pdf(path: Path) -> list[DocumentSection]:
    pdf_mod = None
    for mod_name in ("pypdf", "PyPDF2"):
        try:
            pdf_mod = importlib.import_module(mod_name)
            break
        except ImportError:
            continue
    if pdf_mod is None:
        raise RuntimeError(
            "Leitura de PDF requer a biblioteca opcional 'pypdf' instalada no ambiente."
        )

    reader_cls = getattr(pdf_mod, "PdfReader")
    reader = reader_cls(str(path))
    sections: list[DocumentSection] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            page_text = (page.extract_text() or "").strip()
        except Exception:
            page_text = ""
        if page_text:
            sections.append(DocumentSection(label=f"Página {idx}", text=page_text))
    return sections


def _extract_sections(path: Path) -> list[DocumentSection]:
    suffix = path.suffix.casefold()
    if suffix in {".md", ".txt"}:
        return _extract_markdown_or_text(path)
    if suffix == ".docx":
        return _extract_docx(path)
    if suffix == ".pdf":
        return _extract_pdf(path)
    raise ValueError(f"Formato não suportado: '{suffix or 'sem extensão'}'.")


def _load_authorized_document(
    path_or_name: str,
    authorized_roots: Iterable[Path | str],
) -> DocumentReadResult:
    resolved, err_code, err_msg = _resolve_authorized_file(path_or_name, authorized_roots)
    if resolved is None:
        return DocumentReadResult(
            ok=False,
            message=err_msg or "Documento indisponível.",
            error_code=err_code or "not_found",
        )

    try:
        size_bytes = resolved.stat().st_size
    except OSError as exc:
        return DocumentReadResult(
            ok=False,
            message=f"Não foi possível acessar '{resolved.name}': {exc}",
            error_code="access_error",
        )

    if size_bytes > MAX_DOCUMENT_BYTES:
        return DocumentReadResult(
            ok=False,
            message=f"O arquivo '{resolved.name}' excede o limite de 20 MB.",
            file_name=resolved.name,
            file_path=str(resolved),
            size_bytes=size_bytes,
            error_code="file_too_large",
        )

    suffix = resolved.suffix.casefold()
    if suffix not in SUPPORTED_EXTENSIONS:
        return DocumentReadResult(
            ok=False,
            message=f"Formato não suportado para '{resolved.name}'. Use .md, .txt, .docx ou .pdf.",
            file_name=resolved.name,
            file_path=str(resolved),
            file_format=suffix,
            size_bytes=size_bytes,
            error_code="unsupported_format",
        )

    try:
        sections = _extract_sections(resolved)
    except RuntimeError as exc:
        return DocumentReadResult(
            ok=False,
            message=str(exc),
            file_name=resolved.name,
            file_path=str(resolved),
            file_format=suffix,
            size_bytes=size_bytes,
            error_code="missing_dependency",
        )
    except Exception as exc:
        return DocumentReadResult(
            ok=False,
            message=f"Não foi possível ler '{resolved.name}': {exc}",
            file_name=resolved.name,
            file_path=str(resolved),
            file_format=suffix,
            size_bytes=size_bytes,
            error_code="read_error",
        )

    formatted = "\n\n".join(f"[{sec.label}]\n{sec.text}" for sec in sections)
    return DocumentReadResult(
        ok=True,
        message=f"Documento '{resolved.name}' lido com sucesso.",
        file_name=resolved.name,
        file_path=str(resolved),
        file_format=suffix,
        size_bytes=size_bytes,
        sections=sections,
        content=formatted,
    )


def read_document(
    path_or_name: str,
    authorized_roots: Iterable[Path | str],
    *,
    max_chars: int = 8000,
) -> DocumentReadResult:
    """Lê um documento autorizado retornando metadados e conteúdo com citação de página/seção."""
    result = _load_authorized_document(path_or_name, authorized_roots)
    if not result.ok:
        return result

    truncated = len(result.content) > max_chars
    content = result.content[:max_chars] if truncated else result.content
    header = f"Arquivo: {result.file_name} ({result.file_format}, {len(result.sections)} seção(ões)/página(s))"
    if truncated:
        header += " [conteúdo truncado]"
    return DocumentReadResult(
        ok=True,
        message=f"{header}\n\n{content}" if content else f"{header}\n\n(Sem texto extraível.)",
        file_name=result.file_name,
        file_path=result.file_path,
        file_format=result.file_format,
        size_bytes=result.size_bytes,
        sections=result.sections,
        content=content,
        truncated=truncated,
    )


def search_in_document(
    path_or_name: str,
    query: str,
    authorized_roots: Iterable[Path | str],
    *,
    max_matches: int = 5,
) -> dict[str, object]:
    """Localiza trechos com contexto e página/seção dentro de um documento autorizado."""
    clean_query = (query or "").strip()
    if not clean_query:
        return {"ok": False, "message": "Informe o termo que deseja procurar no documento.", "matches": []}

    doc = _load_authorized_document(path_or_name, authorized_roots)
    if not doc.ok:
        return {"ok": False, "message": doc.message, "error_code": doc.error_code, "matches": []}

    needle = clean_query.casefold()
    matches: list[dict[str, str]] = []
    for sec in doc.sections:
        low_text = sec.text.casefold()
        pos = low_text.find(needle)
        while pos != -1 and len(matches) < max_matches:
            start = max(0, pos - 80)
            end = min(len(sec.text), pos + len(clean_query) + 80)
            snippet = sec.text[start:end].replace("\n", " ").strip()
            matches.append(
                {
                    "file_name": doc.file_name,
                    "location": sec.label,
                    "snippet": snippet,
                }
            )
            pos = low_text.find(needle, pos + len(clean_query))
        if len(matches) >= max_matches:
            break

    if not matches:
        return {
            "ok": True,
            "file_name": doc.file_name,
            "matches": [],
            "message": f"Não encontrei '{clean_query}' em '{doc.file_name}'.",
        }

    lines = [
        f"- {doc.file_name} ({m['location']}): ...{m['snippet']}..."
        for m in matches
    ]
    return {
        "ok": True,
        "file_name": doc.file_name,
        "matches": matches,
        "message": f"Encontrei {len(matches)} trecho(s) em '{doc.file_name}':\n" + "\n".join(lines),
    }


def compare_documents(
    file_a: str,
    file_b: str,
    authorized_roots: Iterable[Path | str],
    *,
    max_diff_lines: int = 60,
) -> dict[str, object]:
    """Compara duas versões de documentos autorizados via `difflib.unified_diff`."""
    doc_a = _load_authorized_document(file_a, authorized_roots)
    if not doc_a.ok:
        return {"ok": False, "message": doc_a.message, "error_code": doc_a.error_code, "diff": ""}

    doc_b = _load_authorized_document(file_b, authorized_roots)
    if not doc_b.ok:
        return {"ok": False, "message": doc_b.message, "error_code": doc_b.error_code, "diff": ""}

    lines_a = doc_a.content.splitlines()
    lines_b = doc_b.content.splitlines()
    diff_lines = list(
        difflib.unified_diff(
            lines_a,
            lines_b,
            fromfile=doc_a.file_name,
            tofile=doc_b.file_name,
            lineterm="",
        )
    )
    if not diff_lines:
        return {
            "ok": True,
            "file_a": doc_a.file_name,
            "file_b": doc_b.file_name,
            "identical": True,
            "diff": "",
            "message": f"Os documentos '{doc_a.file_name}' e '{doc_b.file_name}' têm o mesmo texto.",
        }

    truncated = len(diff_lines) > max_diff_lines
    shown = diff_lines[:max_diff_lines]
    diff_text = "\n".join(shown)
    added = sum(1 for l in diff_lines if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff_lines if l.startswith("-") and not l.startswith("---"))
    summary = (
        f"Comparação entre '{doc_a.file_name}' e '{doc_b.file_name}': "
        f"{added} linha(s) adicionada(s), {removed} removida(s)."
    )
    if truncated:
        summary += f" (mostrando as primeiras {max_diff_lines} linhas do diff)"
    return {
        "ok": True,
        "file_a": doc_a.file_name,
        "file_b": doc_b.file_name,
        "identical": False,
        "added": added,
        "removed": removed,
        "diff": diff_text,
        "truncated": truncated,
        "message": f"{summary}\n\n{diff_text}",
    }


__all__ = [
    "MAX_DOCUMENT_BYTES",
    "SUPPORTED_EXTENSIONS",
    "DocumentReadResult",
    "DocumentSection",
    "compare_documents",
    "read_document",
    "search_in_document",
]
