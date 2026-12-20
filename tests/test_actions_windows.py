"""Black-box unit tests for Win32WindowManager and deterministic window/monitor actions."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from panda.actions.windows import register_windows_actions
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.services.window_manager import (
    MONITORINFOF_PRIMARY,
    SW_MINIMIZE,
    SW_RESTORE,
    SW_SHOW,
    SW_SHOWMAXIMIZED,
    Win32WindowManager,
)


@dataclass
class _FakeWinState:
    hwnd: int
    title: str
    pid: int
    process_name: str
    visible: bool = True
    cloaked: bool = False
    ex_style: int = 0
    minimized: bool = False
    maximized: bool = False
    rect: tuple[int, int, int, int] = (100, 100, 900, 700)


class _FakeUser32:
    def __init__(self, windows: list[_FakeWinState], monitors: list[dict], fg_hwnd: int) -> None:
        self.windows = {w.hwnd: w for w in windows}
        self.z_order = [w.hwnd for w in windows]
        self.monitors = {m["handle"]: m for m in monitors}
        self.monitor_order = [m["handle"] for m in monitors]
        self.fg_hwnd = fg_hwnd
        self.calls: list[tuple] = []

    def EnumWindows(self, cb, lparam: int) -> bool:
        for hwnd in list(self.z_order):
            if not cb(hwnd, lparam):
                break
        return True

    def IsWindowVisible(self, hwnd: int) -> bool:
        return bool(self.windows[hwnd].visible)

    def GetWindowLongW(self, hwnd: int, _idx: int) -> int:
        return self.windows[hwnd].ex_style

    def GetWindowTextLengthW(self, hwnd: int) -> int:
        return len(self.windows[hwnd].title)

    def GetWindowTextW(self, hwnd: int, buf, _max_count: int) -> int:
        buf.value = self.windows[hwnd].title
        return len(self.windows[hwnd].title)

    def GetWindowThreadProcessId(self, hwnd: int, pid_ptr) -> int:
        if pid_ptr is not None:
            ctypes.cast(pid_ptr, ctypes.POINTER(wintypes.DWORD)).contents.value = self.windows[hwnd].pid
        return 1000 + hwnd

    def GetWindowRect(self, hwnd: int, rect_ptr) -> bool:
        r = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
        left, top, right, bottom = self.windows[hwnd].rect
        r.left, r.top, r.right, r.bottom = left, top, right, bottom
        return True

    def IsIconic(self, hwnd: int) -> bool:
        return self.windows[hwnd].minimized

    def IsZoomed(self, hwnd: int) -> bool:
        return self.windows[hwnd].maximized

    def GetWindowPlacement(self, hwnd: int, placement_ptr) -> bool:
        p = ctypes.cast(placement_ptr, ctypes.c_void_p)
        # Re-read via ShowWindow state tracked on fake window
        return True

    def GetForegroundWindow(self) -> int:
        return self.fg_hwnd

    def ShowWindow(self, hwnd: int, cmd: int) -> bool:
        self.calls.append(("ShowWindow", hwnd, cmd))
        win = self.windows[hwnd]
        if cmd == SW_MINIMIZE:
            win.minimized = True
            win.maximized = False
        elif cmd == SW_SHOWMAXIMIZED:
            win.minimized = False
            win.maximized = True
        elif cmd == SW_RESTORE:
            win.minimized = False
            win.maximized = False
        return True

    def SetForegroundWindow(self, hwnd: int) -> bool:
        self.calls.append(("SetForegroundWindow", hwnd))
        self.fg_hwnd = hwnd
        return True

    def BringWindowToTop(self, hwnd: int) -> bool:
        self.calls.append(("BringWindowToTop", hwnd))
        return True

    def AttachThreadInput(self, _a: int, _b: int, _attach: bool) -> bool:
        return True

    def EnumDisplayMonitors(self, _hdc, _clip, cb, lparam: int) -> bool:
        for hmon in self.monitor_order:
            if not cb(hmon, 0, None, lparam):
                break
        return True

    def GetMonitorInfoW(self, hmonitor: int, info_ptr) -> bool:
        m = self.monitors[hmonitor]
        # info_ptr is byref(_MONITORINFOEXW)
        info = info_ptr._obj
        info.rcMonitor.left, info.rcMonitor.top, info.rcMonitor.right, info.rcMonitor.bottom = m["rect"]
        info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom = m["work"]
        info.dwFlags = MONITORINFOF_PRIMARY if m.get("primary") else 0
        info.szDevice = m.get("device", "DISPLAY")
        return True

    def SetWindowPos(self, hwnd: int, _after: int, x: int, y: int, w: int, h: int, _flags: int) -> bool:
        self.calls.append(("SetWindowPos", hwnd, x, y, w, h))
        self.windows[hwnd].rect = (x, y, x + w, y + h)
        return True


def _build_wm(monkeypatch: pytest.MonkeyPatch):
    own_pid = os.getpid()
    windows = [
        _FakeWinState(hwnd=10, title="Panda", pid=own_pid, process_name="python.exe"),
        _FakeWinState(hwnd=20, title="Visual Studio Code", pid=2001, process_name="Code.exe", maximized=True),
        _FakeWinState(hwnd=30, title="Spotify", pid=3001, process_name="Spotify.exe"),
    ]
    # Deliberately supply monitors out of order (right monitor first, left monitor second)
    monitors = [
        {
            "handle": 200,
            "rect": (1920, 0, 3840, 1080),
            "work": (1920, 0, 3840, 1040),
            "primary": False,
            "device": r"\\.\DISPLAY2",
        },
        {
            "handle": 100,
            "rect": (0, 0, 1920, 1080),
            "work": (0, 0, 1920, 1040),
            "primary": True,
            "device": r"\\.\DISPLAY1",
        },
    ]
    fake_user32 = _FakeUser32(windows, monitors, fg_hwnd=20)
    monkeypatch.setattr(
        "panda.services.window_manager.psutil.Process",
        lambda pid: SimpleNamespace(
            name=lambda: next((w.process_name for w in windows if w.pid == pid), "")
        ),
    )

    wm = Win32WindowManager(own_pid=own_pid)
    wm._user32 = fake_user32
    wm._dwmapi = None
    wm._kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 999)
    return wm, fake_user32


def test_win32_window_manager_monitor_ordering_and_move_preserves_maximized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wm, fake_user32 = _build_wm(monkeypatch)

    monitors = wm.list_monitors()
    # Ordered deterministically by (left, top), 1-indexed
    assert [(m.index, m.left, m.is_primary) for m in monitors] == [
        (1, 0, True),
        (2, 1920, False),
    ]

    # Moving maximized hwnd=20 to monitor 2 must restore -> SetWindowPos -> re-maximize
    target_mon = wm.move_window_to_monitor(20, 2)
    assert target_mon.index == 2

    show_and_move = [c for c in fake_user32.calls if c[0] in ("ShowWindow", "SetWindowPos")]
    assert show_and_move[0] == ("ShowWindow", 20, SW_RESTORE)
    assert show_and_move[1][0:2] == ("SetWindowPos", 20)
    assert 1920 <= show_and_move[1][2] < 3840
    assert show_and_move[2] == ("ShowWindow", 20, SW_SHOWMAXIMIZED)
    assert fake_user32.windows[20].maximized is True


def test_windows_actions_exclude_own_pid_and_cycle_focus(
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wm, fake_user32 = _build_wm(monkeypatch)
    action_deps.window_manager = wm
    register_windows_actions(registry, action_deps)

    # list_open_windows excludes Panda's own PID
    list_res = registry.get("list_open_windows").handler(
        registry.validate_call("list_open_windows", {})[1]
    )
    assert list_res.success is True
    assert list_res.data["count"] == 2
    assert [w["hwnd"] for w in list_res.data["windows"]] == [20, 30]

    # focus_window(app_name=None) cycles from foreground hwnd=20 to next Z-order window hwnd=30
    focus_res = registry.get("focus_window").handler(
        registry.validate_call("focus_window", {})[1]
    )
    assert focus_res.success is True
    assert focus_res.data["hwnd"] == 30
    assert fake_user32.fg_hwnd == 30

    # minimize_window / restore_window / maximize_window / move_window_to_monitor with app_name=None target active (30) and never Panda (10)
    min_res = registry.get("minimize_window").handler(
        registry.validate_call("minimize_window", {})[1]
    )
    assert min_res.data["hwnd"] == 30
    assert fake_user32.windows[30].minimized is True

    rest_res = registry.get("restore_window").handler(
        registry.validate_call("restore_window", {"app_name": "spotify"})[1]
    )
    assert rest_res.data["hwnd"] == 30
    assert fake_user32.windows[30].minimized is False

    max_res = registry.get("maximize_window").handler(
        registry.validate_call("maximize_window", {"app_name": "spotify"})[1]
    )
    assert max_res.data["hwnd"] == 30
    assert fake_user32.windows[30].maximized is True

    move_res = registry.get("move_window_to_monitor").handler(
        registry.validate_call("move_window_to_monitor", {"monitor_index": 2})[1]
    )
    assert move_res.success is True
    assert move_res.data["monitor_index"] == 2

    assert all(r.verified for r in (focus_res, min_res, rest_res, max_res, move_res))
    wm.minimize_window = lambda hwnd: True
    failed = registry.get("minimize_window").handler(
        registry.validate_call("minimize_window", {"app_name": "spotify"})[1]
    )
    assert not failed.success and not failed.verified
    assert failed.error_code == "window_state_mismatch"
