"""Modelos Pydantic de domínio para entidades persistidas no SQLite."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class RegisteredApp(BaseModel):
    """Aplicativo cadastrado manualmente ou descoberto no Windows."""

    id: int | None = None
    name: str = Field(..., min_length=1)
    normalized_name: str = ""
    executable_path: str = Field(..., min_length=1)
    launch_args: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    source: Literal["manual", "discovered"] = "manual"
    created_at: str = ""
    updated_at: str = ""


class FavoriteSite(BaseModel):
    """Site favorito cadastrado com URL e apelidos."""

    id: int | None = None
    name: str = Field(..., min_length=1)
    normalized_name: str = ""
    url: str = Field(..., min_length=1)
    aliases: list[str] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""


class RoutineStep(BaseModel):
    """Passo individual de uma rotina multi-ação."""

    action_name: str = Field(..., min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    continue_on_error: bool = False


class Routine(BaseModel):
    """Rotina composta por múltiplas ações e frases-gatilho."""

    id: int | None = None
    name: str = Field(..., min_length=1)
    normalized_name: str = ""
    description: str = ""
    trigger_phrases: list[str] = Field(default_factory=list)
    steps: list[RoutineStep] = Field(default_factory=list)
    target_app: str | None = None
    enabled: bool = True
    created_at: str = ""
    updated_at: str = ""


class MemoryEntry(BaseModel):
    """Memória de longo prazo explícita salva no cofre do usuário."""

    id: int | None = None
    category: Literal["preferencia", "projeto", "fato", "outro"] = "fato"
    title: str = ""
    content: str = Field(..., min_length=1)
    created_at: str = ""
    updated_at: str = ""


class CommandHistoryEntry(BaseModel):
    """Registro de execução e auditoria de comandos no histórico."""

    id: int | None = None
    created_at: str = ""
    source: str = "text"
    raw_input: str
    transcript: str | None = None
    actions: list[dict[str, Any]] = Field(default_factory=list)
    status: str = "success"
    confirmation_state: str = "none"
    assistant_response: str = ""
    error_message: str | None = None
    duration_ms: int = 0
