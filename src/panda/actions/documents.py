"""Ações somente leitura para documentos autorizados (PDF, Word e Markdown/TXT)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.services import document_reader
from panda.services.knowledge_base import KnowledgeBaseIndex


class ReadDocumentArgs(BaseModel):
    """Argumentos para `read_document`."""

    model_config = ConfigDict(extra="forbid")
    file_name: str = Field(..., min_length=1, description="Nome ou caminho autorizado do documento (.md, .txt, .docx, .pdf).")


class SearchInDocumentArgs(BaseModel):
    """Argumentos para `search_in_document`."""

    model_config = ConfigDict(extra="forbid")
    file_name: str = Field(..., min_length=1, description="Nome ou caminho autorizado do documento.")
    query: str = Field(..., min_length=1, description="Termo ou trecho a localizar no documento.")


class CompareDocumentsArgs(BaseModel):
    """Argumentos para `compare_documents`."""

    model_config = ConfigDict(extra="forbid")
    file_a: str = Field(..., min_length=1, description="Primeiro documento (versão base).")
    file_b: str = Field(..., min_length=1, description="Segundo documento (versão comparada).")


class SearchKnowledgeBaseArgs(BaseModel):
    """Argumentos para `search_knowledge_base`."""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(..., min_length=1, description="Termo ou pergunta para buscar na base de conhecimento pessoal.")


def _authorized_roots(deps: ActionDependencies) -> list[Path]:
    roots: list[Path] = []
    for root in getattr(deps.config, "conversation_roots", ()) or ():
        roots.append(Path(root))
    data_dir = getattr(deps.config, "data_dir", None)
    if data_dir is not None:
        roots.append(Path(data_dir) / "Documentos")
    return roots


def register_documents_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Registra as 3 ações somente leitura de documentos no `FunctionRegistry`."""

    def handle_read_document(args: ReadDocumentArgs) -> ActionResult:
        res = document_reader.read_document(args.file_name, _authorized_roots(deps))
        return ActionResult(
            success=res.ok,
            message=res.message,
            error_code=res.error_code,
            data={
                "file_name": res.file_name,
                "file_format": res.file_format,
                "size_bytes": res.size_bytes,
                "sections_count": len(res.sections),
                "truncated": res.truncated,
            },
            context_updates={"last_document": res.file_name} if res.ok and res.file_name else {},
        )

    def handle_search_in_document(args: SearchInDocumentArgs) -> ActionResult:
        res = document_reader.search_in_document(
            args.file_name,
            args.query,
            _authorized_roots(deps),
        )
        ok = bool(res.get("ok"))
        return ActionResult(
            success=ok,
            message=str(res.get("message") or ""),
            error_code=str(res["error_code"]) if res.get("error_code") else None,
            data={"file_name": res.get("file_name", ""), "matches": res.get("matches", [])},
        )

    def handle_compare_documents(args: CompareDocumentsArgs) -> ActionResult:
        res = document_reader.compare_documents(
            args.file_a,
            args.file_b,
            _authorized_roots(deps),
        )
        ok = bool(res.get("ok"))
        return ActionResult(
            success=ok,
            message=str(res.get("message") or ""),
            error_code=str(res["error_code"]) if res.get("error_code") else None,
            data={
                "file_a": res.get("file_a", ""),
                "file_b": res.get("file_b", ""),
                "identical": res.get("identical", False),
            },
        )

    registry.register(
        name="read_document",
        description="Lê um documento (.md, .txt, .docx ou .pdf) dentro das pastas autorizadas, citando arquivo e página/seção.",
        args_model=ReadDocumentArgs,
        handler=handle_read_document,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="documents",
    )
    registry.register(
        name="search_in_document",
        description="Procura trechos dentro de um documento autorizado, retornando contexto e página/seção.",
        args_model=SearchInDocumentArgs,
        handler=handle_search_in_document,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="documents",
    )
    def handle_search_knowledge_base(args: SearchKnowledgeBaseArgs) -> ActionResult:
        if not bool(getattr(deps.config, "knowledge_base_enabled", False)):
            return ActionResult(
                success=False,
                error_code="knowledge_base_disabled",
                message=(
                    "A Base de Conhecimento Pessoal está desativada. "
                    "Ative a opção nas configurações para buscar nos seus documentos."
                ),
            )
        data_dir = getattr(deps.config, "data_dir", None)
        if data_dir is None:
            return ActionResult(
                success=False,
                error_code="knowledge_base_unavailable",
                message="Pasta de dados não configurada para o índice da Base de Conhecimento.",
            )
        kb = KnowledgeBaseIndex(Path(data_dir) / "knowledge_index.db")
        kb.sync(_authorized_roots(deps))
        hits = kb.search(args.query, limit=5)
        if not hits:
            return ActionResult(
                success=True,
                message=f"Não encontrei nada para '{args.query}' na sua Base de Conhecimento.",
                data={"hits": []},
            )
        lines = [
            f"- {h['file_name']} ({h['section']}): {h['snippet']}"
            for h in hits
        ]
        return ActionResult(
            success=True,
            message=f"Encontrei {len(hits)} resultado(s) na sua Base de Conhecimento:\n" + "\n".join(lines),
            data={"hits": hits},
        )

    registry.register(
        name="compare_documents",
        description="Compara duas versões de documentos autorizados e resume as diferenças.",
        args_model=CompareDocumentsArgs,
        handler=handle_compare_documents,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="documents",
    )
    registry.register(
        name="search_knowledge_base",
        description="Busca na Base de Conhecimento Pessoal (SQLite FTS5) em documentos autorizados, citando arquivo e seção/página.",
        args_model=SearchKnowledgeBaseArgs,
        handler=handle_search_knowledge_base,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="documents",
    )


__all__ = ["register_documents_actions"]
