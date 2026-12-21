"""Testes unitários para `set_primary_monitor`."""

from __future__ import annotations

import ctypes
from pathlib import Path
from unittest.mock import MagicMock

from panda.actions.windows import register_windows_actions
from panda.config import PandaConfig
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, SafetyLevel
from panda.registry.security import ConfirmationGate
from panda.services.window_manager import (
    CDS_NORESET,
    CDS_SET_PRIMARY,
    CDS_UPDATEREGISTRY,
    DISP_CHANGE_SUCCESSFUL,
    MonitorInfo,
    Win32WindowManager,
    compute_primary_monitor_positions,
)
from panda.storage.database import DatabaseManager
from panda.storage.repositories import (
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)


def _monitors() -> list[MonitorInfo]:
    return [
        MonitorInfo(
            index=1,
            handle=1,
            left=0,
            top=0,
            right=1920,
            bottom=1080,
            work_left=0,
            work_top=0,
            work_right=1920,
            work_bottom=1040,
            is_primary=True,
            device_name=r"\\.\DISPLAY1",
        ),
        MonitorInfo(
            index=2,
            handle=2,
            left=1920,
            top=120,
            right=3840,
            bottom=1200,
            work_left=1920,
            work_top=120,
            work_right=3840,
            work_bottom=1160,
            is_primary=False,
            device_name=r"\\.\DISPLAY2",
        ),
    ]


def test_compute_primary_monitor_positions():
    plan = compute_primary_monitor_positions(_monitors(), 2)
    by_idx = {m.index: (x, y, prim) for m, x, y, prim in plan}
    assert by_idx[2] == (0, 0, True)
    assert by_idx[1] == (-1920, -120, False)


def test_set_primary_monitor_calls_win32_and_handles_edge_cases():
    wm = Win32WindowManager()
    wm.list_monitors = _monitors  # type: ignore[method-assign]

    calls: list[tuple[object, tuple[int, int] | None, int]] = []

    def _fake_enum(dev_name, mode, dm_ref):
        return 1

    def _fake_change(dev_name, dm_ref, hwnd, flags, lparam):
        pos = None
        if dm_ref is not None:
            dm = dm_ref._obj
            pos = (int(dm.dmPosition.x), int(dm.dmPosition.y))
        calls.append((dev_name, pos, int(flags)))
        return DISP_CHANGE_SUCCESSFUL

    # 1. Monitor já principal -> sucesso sem chamar ChangeDisplaySettingsExW
    ok_same, msg_same = wm.set_primary_monitor(
        1,
        enum_display_settings=_fake_enum,
        change_display_settings=_fake_change,
    )
    assert ok_same is True
    assert "já é o principal" in msg_same
    assert calls == []

    # 2. Monitor inexistente -> falha limpa
    ok_missing, msg_missing = wm.set_primary_monitor(
        9,
        enum_display_settings=_fake_enum,
        change_display_settings=_fake_change,
    )
    assert ok_missing is False
    assert "não encontrado" in msg_missing
    assert calls == []

    # 3. Troca para monitor 2 -> desloca coordenadas e aplica flags corretas
    ok, msg = wm.set_primary_monitor(
        2,
        enum_display_settings=_fake_enum,
        change_display_settings=_fake_change,
    )
    assert ok is True
    assert "Monitor 2" in msg
    assert len(calls) == 3
    assert calls[0] == (r"\\.\DISPLAY1", (-1920, -120), CDS_UPDATEREGISTRY | CDS_NORESET)
    assert calls[1] == (r"\\.\DISPLAY2", (0, 0), CDS_UPDATEREGISTRY | CDS_NORESET | CDS_SET_PRIMARY)
    assert calls[2] == (None, None, 0)


def test_set_primary_monitor_action_requires_confirmation(tmp_path: Path):
    cfg = PandaConfig(data_dir=tmp_path / "data", db_path=tmp_path / "data" / "panda.db")
    db = DatabaseManager(cfg.db_path)
    db.initialize()
    try:
        wm = MagicMock()
        wm.set_primary_monitor.return_value = (True, "Monitor 2 definido como principal.")
        registry = FunctionRegistry()
        deps = ActionDependencies(
            config=cfg,
            db=db,
            settings_repo=SettingsRepo(db),
            apps_repo=AppsRepo(db),
            sites_repo=SitesRepo(db),
            routines_repo=RoutinesRepo(db),
            history_repo=HistoryRepo(db),
            registry=registry,
            confirmation_gate=ConfirmationGate(),
            window_manager=wm,
        )
        register_windows_actions(registry, deps)
        spec = registry.get("set_primary_monitor")
        assert spec.safety_level == SafetyLevel.MODERATE
        assert spec.requires_confirmation is True

        spec, validated = registry.validate_call("set_primary_monitor", {"monitor_index": 2})
        res = spec.handler(validated)
        assert res.success is True
        wm.set_primary_monitor.assert_called_once_with(2)
    finally:
        db.close()
