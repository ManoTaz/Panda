"""Shared Pytest fixtures for the Panda Stage 1 automated test suite."""

from __future__ import annotations

import io
import math
import struct
import wave
from pathlib import Path

import pytest

from panda.actions.core_actions import register_core_actions
from panda.config import PandaConfig
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.registry.security import ConfirmationGate
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)


def make_pcm_bytes(duration_ms: int = 200, sample_rate: int = 16000, amplitude: int = 1200) -> bytes:
    """Generate deterministic 16-bit mono PCM sine-wave bytes."""
    n_samples = max(1, int(sample_rate * (duration_ms / 1000.0)))
    samples = [
        int(amplitude * math.sin(2.0 * math.pi * 440.0 * (i / sample_rate)))
        for i in range(n_samples)
    ]
    return struct.pack(f"<{n_samples}h", *samples)


def make_wav_bytes(duration_ms: int = 200, sample_rate: int = 16000, amplitude: int = 1200) -> bytes:
    """Generate deterministic 16-bit mono WAV bytes in memory."""
    pcm = make_pcm_bytes(duration_ms=duration_ms, sample_rate=sample_rate, amplitude=amplitude)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


@pytest.fixture
def panda_config(tmp_path: Path) -> PandaConfig:
    """Isolated PandaConfig rooted inside pytest tmp_path."""
    data_dir = tmp_path / "panda_data"
    return PandaConfig(data_dir=data_dir, db_path=data_dir / "panda.db")


@pytest.fixture
def db_manager(panda_config: PandaConfig) -> DatabaseManager:
    """Initialized SQLite DatabaseManager closed automatically after the test."""
    db = DatabaseManager(panda_config.db_path)
    db.initialize()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def settings_repo(db_manager: DatabaseManager) -> SettingsRepo:
    return SettingsRepo(db_manager)


@pytest.fixture
def apps_repo(db_manager: DatabaseManager) -> AppsRepo:
    return AppsRepo(db_manager)


@pytest.fixture
def sites_repo(db_manager: DatabaseManager) -> SitesRepo:
    return SitesRepo(db_manager)


@pytest.fixture
def routines_repo(db_manager: DatabaseManager) -> RoutinesRepo:
    return RoutinesRepo(db_manager)


@pytest.fixture
def history_repo(db_manager: DatabaseManager) -> HistoryRepo:
    return HistoryRepo(db_manager)


@pytest.fixture
def registry() -> FunctionRegistry:
    return FunctionRegistry()


@pytest.fixture
def confirmation_gate() -> ConfirmationGate:
    return ConfirmationGate(ttl_seconds=60)


@pytest.fixture
def action_deps(
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    confirmation_gate: ConfirmationGate,
) -> ActionDependencies:
    return ActionDependencies(
        config=panda_config,
        db=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        confirmation_gate=confirmation_gate,
    )


@pytest.fixture
def core_registry(registry: FunctionRegistry, action_deps: ActionDependencies) -> FunctionRegistry:
    """FunctionRegistry pre-populated with Milestone 1 core actions."""
    register_core_actions(registry, action_deps)
    return registry


@pytest.fixture
def sample_pcm_bytes() -> bytes:
    return make_pcm_bytes()


@pytest.fixture
def sample_wav_bytes() -> bytes:
    return make_wav_bytes()
