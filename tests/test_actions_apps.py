"""Black-box unit tests for AppDiscoveryService and Windows application actions."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from panda.actions.apps import CloseAppArgs, register_apps_actions
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, SafetyLevel
from panda.services.app_discovery import AppDiscoveryService, default_start_menu_dirs
from panda.storage.models import RegisteredApp
from panda.storage.repositories import AppsRepo


def test_app_discovery_registry_and_start_menu_preserves_manual_aliases(
    tmp_path: Path,
    apps_repo: AppsRepo,
) -> None:
    code_exe = tmp_path / "Code.exe"
    code_exe.write_bytes(b"MZ")
    spotify_exe = tmp_path / "Spotify.exe"
    spotify_exe.write_bytes(b"MZ")

    start_menu = tmp_path / "StartMenu"
    start_menu.mkdir()
    (start_menu / "Spotify.lnk").write_bytes(b"LNK")
    (start_menu / "Desinstalar Spotify.lnk").write_bytes(b"LNK")
    (start_menu / "Prompt.lnk").write_bytes(b"LNK")

    # User manually registered VS Code with custom aliases before discovery runs
    manual = apps_repo.add_or_update(
        RegisteredApp(
            name="Meu VS Code",
            executable_path=str(code_exe),
            aliases=["editor favorito", "vscode"],
            source="manual",
        )
    )

    def fake_reg_reader() -> list[tuple[str, str]]:
        return [
            ("Visual Studio Code", str(code_exe)),
            ("PowerShell", r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"),
        ]

    def fake_shortcut_resolver(lnk_path: Path) -> tuple[str, list[str]] | None:
        if lnk_path.name == "Spotify.lnk":
            return (str(spotify_exe), ["--minimized"])
        if lnk_path.name == "Prompt.lnk":
            return (r"C:\Windows\System32\cmd.exe", [])
        return None

    discovery = AppDiscoveryService(
        registry_reader=fake_reg_reader,
        start_menu_dirs=[start_menu],
        shortcut_resolver=fake_shortcut_resolver,
        which_resolver=lambda _name: None,
    )

    synced = discovery.sync_to_repo(apps_repo)
    names = {a.name for a in synced}
    assert "Meu VS Code" in names
    assert "Spotify" in names
    # Shell interpreters and uninstallers must never be discovered
    assert not any("powershell" in a.name.lower() or "prompt" in a.name.lower() for a in synced)
    assert not any("desinstalar" in a.name.lower() for a in synced)

    reloaded_manual = apps_repo.get_by_id(manual.id)
    assert reloaded_manual is not None
    assert reloaded_manual.source == "manual"
    assert "editor favorito" in reloaded_manual.aliases
    assert "vs code" in [a.lower() for a in reloaded_manual.aliases]


def test_register_app_open_app_and_list_installed_apps(
    tmp_path: Path,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_exe = tmp_path / "MeuEditor.exe"
    app_exe.write_bytes(b"MZ")

    discovery = AppDiscoveryService(
        registry_reader=lambda: [],
        start_menu_dirs=[],
        which_resolver=lambda _q: None,
    )
    register_apps_actions(registry, action_deps, discovery_service=discovery)

    # Rejects shell interpreters
    for blocked in ("cmd.exe", "powershell.exe", "pwsh.exe"):
        res_blocked = registry.get("register_app").handler(
            registry.validate_call(
                "register_app",
                {"name": blocked, "executable_path": blocked, "aliases": []},
            )[1]
        )
        assert res_blocked.success is False
        assert res_blocked.error_code == "blocked_shell_interpreter"

        open_blocked = registry.get("open_app").handler(
            registry.validate_call("open_app", {"app_name": blocked})[1]
        )
        assert open_blocked.success is False
        assert open_blocked.error_code == "blocked_shell_interpreter"

    # Manual registration with multiple aliases
    reg_spec, reg_args = registry.validate_call(
        "register_app",
        {
            "name": "Meu Editor",
            "executable_path": str(app_exe),
            "aliases": ["editor", "bloco"],
        },
    )
    reg_res = reg_spec.handler(reg_args)
    assert reg_res.success is True
    assert action_deps.apps_repo.get_by_name_or_alias("bloco") is not None

    # Open by alias using subprocess.Popen(..., shell=False)
    launched: list[tuple[list[str], bool]] = []
    monkeypatch.setattr(
        "panda.actions.apps.subprocess.Popen",
        lambda cmd, shell=True: launched.append((list(cmd), shell)) or SimpleNamespace(pid=4321),
    )
    open_spec, open_args = registry.validate_call("open_app", {"app_name": "bloco"})
    open_res = open_spec.handler(open_args)
    assert open_res.success is True
    assert open_res.context_updates == {"last_app": "Meu Editor"}
    assert launched == [([str(app_exe.resolve())], False)]

    # List installed apps with query filter
    list_spec, list_args = registry.validate_call("list_installed_apps", {"query": "editor"})
    list_res = list_spec.handler(list_args)
    assert list_res.success is True
    assert list_res.data["count"] == 1
    assert list_res.data["apps"][0]["name"] == "Meu Editor"


def test_close_app_confirmation_wm_close_force_and_protected_processes(
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wm_closed_pids: list[set[int]] = []
    terminated: list[int] = []
    killed: list[int] = []

    register_apps_actions(
        registry,
        action_deps,
        discovery_service=AppDiscoveryService(
            registry_reader=lambda: [],
            start_menu_dirs=[],
            which_resolver=lambda _q: None,
        ),
        window_closer=lambda pids: wm_closed_pids.append(set(pids)) or len(pids),
    )

    spec = registry.get("close_app")
    assert spec.requires_confirmation is True
    assert registry.needs_confirmation(spec, CloseAppArgs(app_name="notepad", force=False)) is True
    assert registry.needs_confirmation(spec, CloseAppArgs(app_name="notepad", force=True)) is True

    # Protected system processes blocked even before iterating or with force=True
    for protected_name in ("System", "csrss.exe", "lsass.exe"):
        prot_res = spec.handler(CloseAppArgs(app_name=protected_name, force=True))
        assert prot_res.success is False
        assert prot_res.error_code == "protected_process"

    class _FakeProc:
        def __init__(self, pid: int, name: str, exe: str) -> None:
            self.pid = pid
            self.info = {"pid": pid, "name": name, "exe": exe}

        def terminate(self) -> None:
            terminated.append(self.pid)

        def kill(self) -> None:
            killed.append(self.pid)

    fake_procs = [
        _FakeProc(os.getpid(), "python.exe", "python.exe"),
        _FakeProc(8881, "notepad.exe", r"C:\Windows\notepad.exe"),
    ]
    monkeypatch.setattr("panda.actions.apps.psutil.process_iter", lambda _attrs: list(fake_procs))
    monkeypatch.setattr("panda.actions.apps.is_protected_system_process", lambda target: str(target).lower() in {"system", "csrss.exe", "lsass.exe"})

    # 1) When WM_CLOSE succeeds and process exits, terminate/kill are not called
    monkeypatch.setattr("panda.actions.apps.psutil.wait_procs", lambda procs, timeout=1.2: (list(procs), []))
    soft_res = spec.handler(CloseAppArgs(app_name="notepad", force=False))
    assert soft_res.success is True
    assert soft_res.data["safety_level"] == SafetyLevel.MODERATE.value
    assert soft_res.data["force"] is False
    assert wm_closed_pids == [{8881}]
    assert terminated == []

    # 2) When WM_CLOSE leaves process running (e.g. minimized to tray), never escalate without explicit authorization
    monkeypatch.setattr("panda.actions.apps.psutil.wait_procs", lambda procs, timeout=1.2: ([], list(procs)))
    escalated_res = spec.handler(CloseAppArgs(app_name="notepad", force=False))
    assert not escalated_res.success
    assert not terminated and not killed
    assert soft_res.verified
    failed = spec.handler(CloseAppArgs(app_name="notepad", force=True))
    assert not failed.success
    assert terminated == [8881]
    assert killed == [8881]

    # 3) force=True terminates/kills directly and reports DESTRUCTIVE safety level
    terminated.clear()
    killed.clear()
    monkeypatch.setattr("panda.actions.apps.psutil.wait_procs",
                        lambda procs, timeout: (list(procs), []) if timeout == 0.8 else ([], list(procs)))
    hard_res = spec.handler(CloseAppArgs(app_name="notepad", force=True))
    assert hard_res.success and hard_res.verified
    assert hard_res.data["safety_level"] == SafetyLevel.DESTRUCTIVE.value
    assert hard_res.data["force"] is True
    assert terminated == [8881]
    assert killed == [8881]


def test_close_app_matches_multiword_browser_like_zen_browser(
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_apps_actions(
        registry,
        action_deps,
        discovery_service=AppDiscoveryService(
            registry_reader=lambda: [],
            start_menu_dirs=[],
            which_resolver=lambda _q: None,
        ),
        window_closer=lambda pids: len(pids),
    )

    class _FakeZenProc:
        def __init__(self, pid: int, name: str, exe: str) -> None:
            self.pid = pid
            self.info = {"pid": pid, "name": name, "exe": exe}

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            pass

    monkeypatch.setattr(
        "panda.actions.apps.psutil.process_iter",
        lambda _attrs: [_FakeZenProc(9912, "zen.exe", r"C:\Program Files\Zen Browser\zen.exe")],
    )
    monkeypatch.setattr(
        "panda.actions.apps.psutil.wait_procs",
        lambda procs, timeout=1.2: (list(procs), []),
    )
    monkeypatch.setattr("panda.actions.apps.is_protected_system_process", lambda _t: False)

    spec = registry.get("close_app")
    res = spec.handler(CloseAppArgs(app_name="Zen Browser"))
    assert res.success is True
    assert res.data["pids"] == [9912]


def test_app_discovery_handles_permission_error_in_start_menu_without_crashing(
    tmp_path: Path,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restricted_dir = tmp_path / "RestrictedStartMenu"
    restricted_dir.mkdir()
    accessible_dir = tmp_path / "AccessibleStartMenu"
    accessible_dir.mkdir()
    sibling_lnk = accessible_dir / "MeuApp.lnk"
    sibling_lnk.write_bytes(b"LNK")
    target_exe = tmp_path / "MeuApp.exe"
    target_exe.write_bytes(b"MZ")

    real_scandir = os.scandir

    def fake_scandir(path):
        if Path(path) == restricted_dir:
            raise PermissionError(13, "Acesso negado", str(path))
        return real_scandir(path)

    monkeypatch.setattr("panda.services.app_discovery.os.scandir", fake_scandir)

    discovery = AppDiscoveryService(
        registry_reader=lambda: [],
        start_menu_dirs=[restricted_dir, accessible_dir],
        shortcut_resolver=lambda p: (str(target_exe), []) if p == sibling_lnk else None,
        which_resolver=lambda _q: None,
    )

    found = discovery.scan_start_menu()
    assert [app.name for app in found] == ["MeuApp"]

    # default_start_menu_dirs also ignores PermissionError on Path.is_dir()
    monkeypatch.setenv("ProgramData", str(restricted_dir.parent))
    monkeypatch.setenv("APPDATA", str(tmp_path / "NoAppData"))
    orig_is_dir = Path.is_dir

    def fake_is_dir(self: Path) -> bool:
        if "Microsoft\\Windows\\Start Menu\\Programs" in str(self):
            raise PermissionError(13, "Acesso negado", str(self))
        return orig_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", fake_is_dir)
    assert default_start_menu_dirs() == []

    # open_app works cleanly when discovery encounters restricted folders
    launched: list[tuple[list[str], bool]] = []
    monkeypatch.setattr(
        "panda.actions.apps.subprocess.Popen",
        lambda cmd, shell=True: launched.append((list(cmd), shell)) or SimpleNamespace(pid=555),
    )
    register_apps_actions(registry, action_deps, discovery_service=discovery)
    open_res = registry.get("open_app").handler(
        registry.validate_call("open_app", {"app_name": "MeuApp"})[1]
    )
    assert open_res.success is True
    assert launched == [([str(target_exe)], False)]

