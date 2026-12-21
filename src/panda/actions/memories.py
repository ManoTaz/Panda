"""Ações explícitas de Memória de Longo Prazo no cofre (Fase 3.4)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.storage.models import MemoryEntry
from panda.storage.repositories import MemoriesRepo


class RememberInfoArgs(BaseModel):
    """Argumentos para `remember_info`."""

    model_config = ConfigDict(extra="forbid")
    content: str = Field(..., min_length=1, description="Informação, preferência ou projeto que o usuário pediu para lembrar.")
    category: Literal["preferencia", "projeto", "fato", "outro"] = Field(
        default="fato",
        description="Categoria da memória: preferencia, projeto, fato ou outro.",
    )
    title: str = Field(default="", description="Título curto opcional para identificar a memória.")


class RecallMemoriesArgs(BaseModel):
    """Argumentos para `recall_memories`."""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(default="", description="Termo de busca opcional; se vazio, lista as memórias mais recentes.")


class ForgetMemoryArgs(BaseModel):
    """Argumentos para `forget_memory`."""

    model_config = ConfigDict(extra="forbid")
    query_or_id: str = Field(..., min_length=1, description="ID numérico ou trecho da memória a esquecer.")


def register_memories_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Registra as 3 ações de Memória de Longo Prazo no `FunctionRegistry`."""
    repo = MemoriesRepo(deps.db)

    def handle_remember_info(args: RememberInfoArgs) -> ActionResult:
        saved = repo.add(
            MemoryEntry(
                category=args.category,
                title=args.title.strip(),
                content=args.content.strip(),
            )
        )
        label = saved.title or saved.content[:50]
        return ActionResult(
            success=True,
            message=f"Guardei na memória ({saved.category}): {label}.",
            data={"memory_id": saved.id, "category": saved.category, "title": saved.title},
        )

    def handle_recall_memories(args: RecallMemoriesArgs) -> ActionResult:
        items = repo.search(args.query, limit=12) if args.query.strip() else repo.list_all(limit=12)
        if not items:
            msg = (
                f"Não encontrei memórias para '{args.query}'."
                if args.query.strip()
                else "Você ainda não salvou nenhuma memória de longo prazo."
            )
            return ActionResult(success=True, message=msg, data={"memories": []})
        lines = [
            f"- [#{m.id} | {m.category}] {(m.title + ': ') if m.title else ''}{m.content}"
            for m in items
        ]
        return ActionResult(
            success=True,
            message=f"Memórias encontradas ({len(items)}):\n" + "\n".join(lines),
            data={"memories": [m.model_dump() for m in items]},
        )

    def handle_forget_memory(args: ForgetMemoryArgs) -> ActionResult:
        token = args.query_or_id.strip()
        target: MemoryEntry | None = None
        if token.isdigit():
            mem_id = int(token)
            all_items = repo.list_all()
            target = next((m for m in all_items if m.id == mem_id), None)
        else:
            found = repo.search(token, limit=1)
            target = found[0] if found else None

        if target is None or target.id is None:
            return ActionResult(
                success=False,
                error_code="memory_not_found",
                message=f"Não encontrei nenhuma memória correspondente a '{token}'.",
            )
        repo.delete(target.id)
        label = target.title or target.content[:50]
        return ActionResult(
            success=True,
            message=f"Esqueci a memória #{target.id}: {label}.",
            data={"deleted_id": target.id},
        )

    registry.register(
        name="remember_info",
        description="Salva uma informação, preferência ou projeto na memória de longo prazo do cofre (somente quando o usuário pedir explicitamente).",
        args_model=RememberInfoArgs,
        handler=handle_remember_info,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="memory",
    )
    registry.register(
        name="recall_memories",
        description="Consulta memórias de longo prazo salvas no cofre por termo ou lista as mais recentes.",
        args_model=RecallMemoriesArgs,
        handler=handle_recall_memories,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="memory",
    )
    registry.register(
        name="forget_memory",
        description="Apaga uma memória de longo prazo do cofre pelo ID ou termo (exige confirmação).",
        args_model=ForgetMemoryArgs,
        handler=handle_forget_memory,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=True,
        category="memory",
    )


__all__ = ["register_memories_actions"]
