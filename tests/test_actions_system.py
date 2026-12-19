"""Black-box unit tests for deterministic Windows system actions."""

from __future__ import annotations

import ctypes
from pathlib import Path
from types import SimpleNamespace

import pytest

from panda.actions.system import register_system_actions
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, SafetyLevel


def test_system_power_actions_metadata_and_execution(
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_system_actions(registry, action_deps)

    for action_name in ("sleep_computer", "shutdown_computer", "restart_computer"):
        spec = registry.get(action_name)
        assert spec.safety_level == SafetyLevel.DESTRUCTIVE
        assert spec.requires_confirmation is True

    # lock_computer -> LockWorkStation
    locked_calls: list[bool] = []
    fake_user32 = SimpleNamespace(LockWorkStation=lambda: locked_calls.append(True) or 1)

    class _FakeSuspendFn:
        def __init__(self) -> None:
            self.argtypes = None
            self.restype = None
            self.calls: list[tuple[int, int, int]] = []

        def __call__(self, a: int, b: int, c: int) -> int:
            self.calls.append((a, b, c))
            return 1

    fake_suspend = _FakeSuspendFn()
    fake_powrprof = SimpleNamespace(SetSuspendState=fake_suspend)
    monkeypatch.setattr(
        "panda.actions.system.ctypes.windll",
        SimpleNamespace(user32=fake_user32, powrprof=fake_powrprof),
    )

    lock_res = registry.get("lock_computer").handler(
        registry.validate_call("lock_computer", {})[1]
    )
    assert lock_res.success is True
    assert locked_calls == [True]

    sleep_res = registry.get("sleep_computer").handler(
        registry.validate_call("sleep_computer", {})[1]
    )
    assert sleep_res.success is True
    assert fake_suspend.argtypes == [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
    assert fake_suspend.restype == ctypes.c_ubyte
    assert fake_suspend.calls == [(0, 0, 0)]

    # shutdown_computer & restart_computer use shutdown.exe with shell=False
    subproc_calls: list[tuple[list[str], bool]] = []
    monkeypatch.setattr(
        "panda.actions.system.subprocess.run",
        lambda cmd, shell=True, **_kwargs: subproc_calls.append((list(cmd), shell))
        or SimpleNamespace(returncode=0),
    )

    shut_res = registry.get("shutdown_computer").handler(
        registry.validate_call("shutdown_computer", {"delay_seconds": 30})[1]
    )
    assert shut_res.success is True
    assert shut_res.data["delay_seconds"] == 30

    rest_res = registry.get("restart_computer").handler(
        registry.validate_call("restart_computer", {"delay_seconds": 0})[1]
    )
    assert rest_res.success is True

    assert subproc_calls == [
        (["shutdown.exe", "/s", "/t", "30"], False),
        (["shutdown.exe", "/r", "/t", "0"], False),
    ]


def test_open_path_friendly_folders_and_security_blocks(
    tmp_path: Path,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_system_actions(registry, action_deps)

    fake_home = tmp_path / "UserHome"
    downloads_dir = fake_home / "Downloads"
    downloads_dir.mkdir(parents=True)
    safe_note = downloads_dir / "relatorio.txt"
    safe_note.write_text("dados", encoding="utf-8")

    bad_exe = downloads_dir / "instalador.exe"
    bad_exe.write_bytes(b"MZ")
    bad_ps1 = downloads_dir / "script.ps1"
    bad_ps1.write_text("Write-Host 1", encoding="utf-8")

    opened_paths: list[str] = []
    monkeypatch.setattr("panda.registry.security.Path.home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr("panda.actions.system.os.startfile", lambda p: opened_paths.append(p))

    spec = registry.get("open_path")

    # Friendly pt-BR alias "downloads"
    res_dir = spec.handler(registry.validate_call("open_path", {"path": "downloads"})[1])
    assert res_dir.success is True
    assert res_dir.data["is_dir"] is True

    # Safe text file
    res_file = spec.handler(registry.validate_call("open_path", {"path": str(safe_note)})[1])
    assert res_file.success is True
    assert opened_paths == [str(downloads_dir.resolve()), str(safe_note.resolve())]

    # Rejects UNC and executable/script extensions
    for unsafe in (r"\\server\share\doc.txt", str(bad_exe), str(bad_ps1)):
        res_bad = spec.handler(registry.validate_call("open_path", {"path": unsafe})[1])
        assert res_bad.success is False
        assert res_bad.error_code == "unsafe_path"


def test_get_system_info_categories(
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
) -> None:
    register_system_actions(registry, action_deps)
    spec = registry.get("get_system_info")

    res_all = spec.handler(registry.validate_call("get_system_info", {"category": "all"})[1])
    assert res_all.success is True
    assert {"os", "cpu", "memory", "disk", "battery"}.issubset(res_all.data["info"].keys())

    res_ram = spec.handler(registry.validate_call("get_system_info", {"category": "ram"})[1])
    assert res_ram.success is True
    assert res_ram.data["category"] == "memory"
    assert res_ram.data["info"]["memory"]["total_gb"] > 0

    res_bad = spec.handler(registry.validate_call("get_system_info", {"category": "invalida"})[1])
    assert res_bad.success is False
    assert res_bad.error_code == "invalid_category"
