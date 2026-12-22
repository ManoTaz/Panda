"""Esquemas de ações, resultados, dependências e exceções do registro."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from panda.config import PandaConfig
    from panda.registry.registry import FunctionRegistry
    from panda.registry.security import ConfirmationGate
    from panda.storage.database import DatabaseManager
    from panda.storage.repositories import (
        AppsRepo,
        HistoryRepo,
        RoutinesRepo,
        SettingsRepo,
        SitesRepo,
    )


class SafetyLevel(str, Enum):
    """Nível de risco associado a uma ação registrada."""

    SAFE = "safe"
    MODERATE = "moderate"
    DESTRUCTIVE = "destructive"


class ToolCall(BaseModel):
    """Chamada estruturada de ferramenta selecionada pela IA ou por rotina."""

    id: str = ""
    name: str = Field(..., min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    continue_on_error: bool = False


class ActionResult(BaseModel):
    """Resultado determinístico retornado por qualquer ação executada."""

    success: bool
    verified: bool = False
    message: str
    data: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    follow_up_calls: list[ToolCall] = Field(default_factory=list)
    context_updates: dict[str, Any] = Field(default_factory=dict)


class RegistryError(Exception):
    """Erro base do registro de funções."""


class ActionNotFoundError(RegistryError):
    """Ação solicitada não está registrada."""


class ActionValidationError(RegistryError):
    """Argumentos fornecidos para uma ação são inválidos."""


@dataclass(slots=True)
class ActionSpec:
    """Metadados e handler tipado de uma ação registrada."""

    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[BaseModel], ActionResult]
    safety_level: SafetyLevel = SafetyLevel.SAFE
    requires_confirmation: bool = False
    category: str = "core"
    confirmation_predicate: Callable[[BaseModel], bool] | None = None


@dataclass
class ActionDependencies:
    """Contêiner de dependências injetadas para handlers de ações."""

    config: PandaConfig
    db: DatabaseManager
    settings_repo: SettingsRepo
    apps_repo: AppsRepo
    sites_repo: SitesRepo
    routines_repo: RoutinesRepo
    history_repo: HistoryRepo
    registry: FunctionRegistry
    confirmation_gate: ConfirmationGate
    window_manager: Any | None = None
    audio_backend: Any | None = None
    local_music_service: Any | None = None
    spotify_service: Any | None = None
    perception_service: Any | None = None
    ui_action_service: Any | None = None
    focus_service: Any | None = None
    reminders_service: Any | None = None
    on_free_vram: Callable[[], str] | None = None
