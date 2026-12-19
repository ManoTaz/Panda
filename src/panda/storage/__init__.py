"""Camada de persistência SQLite do Panda."""

from panda.storage.database import DatabaseManager
from panda.storage.models import (
    CommandHistoryEntry,
    FavoriteSite,
    RegisteredApp,
    Routine,
    RoutineStep,
)
from panda.storage.repositories import (
    DEFAULT_PREFERENCES,
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
    normalize_text,
)

__all__ = [
    "AppsRepo",
    "CommandHistoryEntry",
    "DEFAULT_PREFERENCES",
    "DatabaseManager",
    "FavoriteSite",
    "HistoryRepo",
    "RegisteredApp",
    "Routine",
    "RoutineStep",
    "RoutinesRepo",
    "SettingsRepo",
    "SitesRepo",
    "normalize_text",
]
