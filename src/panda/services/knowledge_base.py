"""Base de Conhecimento Pessoal usando SQLite FTS5 nativo (Fase 3.3).

Indexa de forma optativa e incremental apenas documentos (.md, .txt, .docx, .pdf)
dentro das pastas autorizadas, respeitando bloqueios de credenciais e limite de 20 MB.
Ao revogar uma pasta ou remover um arquivo, os registros são apagados do índice.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from panda.services.document_reader import (
    MAX_DOCUMENT_BYTES,
    SUPPORTED_EXTENSIONS,
    _extract_sections,
    _is_credential_name,
    _is_within_roots,
    _normalize_roots,
)

_FTS_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass(frozen=True)
class KnowledgeSyncStats:
    """Resumo da sincronização incremental do índice."""

    indexed: int = 0
    skipped: int = 0
    removed: int = 0


def _sanitize_fts_query(query: str) -> str:
    """Remove operadores e pontuação especial do FTS5 para evitar erros de sintaxe."""
    tokens = [t for t in _FTS_TOKEN_RE.findall(query or "") if len(t) >= 2]
    if not tokens:
        return ""
    return " OR ".join(f'"{tok}"' for tok in tokens[:12])


class KnowledgeBaseIndex:
    """Índice FTS5 local e incremental salvo em `data_dir / 'knowledge_index.db'`."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kb_files (
                    file_path TEXT PRIMARY KEY,
                    file_name TEXT NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
                    file_path UNINDEXED,
                    file_name,
                    section,
                    content
                )
                """
            )
            conn.commit()

    def sync(self, authorized_roots: Iterable[Path | str]) -> KnowledgeSyncStats:
        """Sincroniza de forma incremental e remove arquivos revogados ou apagados."""
        roots = _normalize_roots(authorized_roots)
        indexed = 0
        skipped = 0
        removed = 0

        with self._connect() as conn:
            existing_rows = {
                str(row["file_path"]): (int(row["mtime_ns"]), int(row["size_bytes"]))
                for row in conn.execute(
                    "SELECT file_path, mtime_ns, size_bytes FROM kb_files"
                ).fetchall()
            }

            current_paths: set[str] = set()
            for root in roots:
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
                        try:
                            resolved = item.resolve()
                            if not _is_within_roots(resolved, roots):
                                continue
                            st = resolved.stat()
                        except OSError:
                            continue
                        if st.st_size > MAX_DOCUMENT_BYTES:
                            continue

                        key = str(resolved)
                        current_paths.add(key)
                        prev = existing_rows.get(key)
                        if prev == (int(st.st_mtime_ns), int(st.st_size)):
                            skipped += 1
                            continue

                        try:
                            sections = _extract_sections(resolved)
                        except Exception:
                            continue

                        conn.execute("DELETE FROM kb_fts WHERE file_path = ?", (key,))
                        for sec in sections:
                            if sec.text.strip():
                                conn.execute(
                                    "INSERT INTO kb_fts (file_path, file_name, section, content) VALUES (?, ?, ?, ?)",
                                    (key, resolved.name, sec.label, sec.text),
                                )
                        conn.execute(
                            """
                            INSERT INTO kb_files (file_path, file_name, mtime_ns, size_bytes)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(file_path) DO UPDATE SET
                                file_name = excluded.file_name,
                                mtime_ns = excluded.mtime_ns,
                                size_bytes = excluded.size_bytes
                            """,
                            (key, resolved.name, int(st.st_mtime_ns), int(st.st_size)),
                        )
                        indexed += 1
                except OSError:
                    continue

            # Revogação limpa: remove registros de arquivos que não existem mais ou saíram das raízes.
            for old_path in list(existing_rows.keys()):
                if old_path not in current_paths:
                    conn.execute("DELETE FROM kb_fts WHERE file_path = ?", (old_path,))
                    conn.execute("DELETE FROM kb_files WHERE file_path = ?", (old_path,))
                    removed += 1

            conn.commit()

        return KnowledgeSyncStats(indexed=indexed, skipped=skipped, removed=removed)

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, str]]:
        """Busca trechos relevantes no índice FTS5 citando arquivo e seção/página."""
        fts_query = _sanitize_fts_query(query)
        if not fts_query:
            return []
        max_items = max(1, int(limit))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT file_path, file_name, section,
                       snippet(kb_fts, 3, '', '', '...', 24) AS snip
                FROM kb_fts
                WHERE kb_fts MATCH ?
                ORDER BY bm25(kb_fts)
                LIMIT ?
                """,
                (fts_query, max_items),
            ).fetchall()
        return [
            {
                "file_name": str(row["file_name"]),
                "file_path": str(row["file_path"]),
                "section": str(row["section"]),
                "snippet": str(row["snip"] or "").replace("\n", " ").strip(),
            }
            for row in rows
        ]

    def clear(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM kb_fts")
            conn.execute("DELETE FROM kb_files")
            conn.commit()


__all__ = ["KnowledgeBaseIndex", "KnowledgeSyncStats"]
