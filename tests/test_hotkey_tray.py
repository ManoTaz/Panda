"""Black-box headless Qt tests for GlobalHotkeyFilter/Manager, PandaTrayIcon, and closeEvent."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import ctypes
import ctypes.wintypes as wintypes
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from panda.actions.registration import register_all_actions
from panda.audio.capture import BufferCapture
from panda.config import PandaConfig
from panda.core.orchestrator import PandaOrchestrator
from panda.gui.hotkey import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    WM_HOTKEY,
    GlobalHotkeyFilter,
    GlobalHotkeyManager,
    parse_hotkey,
)
from panda.gui.main_window import MainWindow
from panda.gui.tray import PandaTrayIcon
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
from panda.stt.faster_whisper_stt import MockSTTEngine
from panda.tts.base import NullTTSEngine


@pytest.fixture
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.mark.parametrize(
    ("hotkey_str", "expected"),
    [
        ("Ctrl+Alt+Space", (MOD_CONTROL | MOD_ALT, 0x20)),
        ("Ctrl+Shift+F12", (MOD_CONTROL | MOD_SHIFT, 0x7B)),
    ],
)
def test_parse_hotkey_valid(hotkey_str: str, expected: tuple[int, int]) -> None:
    assert parse_hotkey(hotkey_str) == expected


@pytest.mark.parametrize(
    "bad_hotkey",
    [
        "",
        "   ",
        "Ctrl+",
        "Space",  # missing modifier for non-function key
        "Ctrl+UnknownKeyName",
        "Ctrl+A+B",
    ],
)
def test_parse_hotkey_invalid(bad_hotkey: str) -> None:
    with pytest.raises(ValueError):
        parse_hotkey(bad_hotkey)


def test_global_hotkey_filter_handles_wm_hotkey_from_msg_address() -> None:
    fired: list[bool] = []
    flt = GlobalHotkeyFilter(hotkey_id=7, callback=lambda: fired.append(True))

    msg = wintypes.MSG()
    msg.message = WM_HOTKEY
    msg.wParam = 7
    addr = ctypes.addressof(msg)

    handled, result = flt.nativeEventFilter(b"windows_generic_MSG", addr)
    assert handled is True
    assert result == 0
    assert fired == [True]

    # Wrong hotkey_id must be ignored
    msg.wParam = 99
    assert flt.nativeEventFilter(b"windows_generic_MSG", addr) == (False, 0)

    # Non-WM_HOTKEY message must be ignored
    msg.wParam = 7
    msg.message = 0x0001
    assert flt.nativeEventFilter(b"windows_generic_MSG", addr) == (False, 0)

    # Non-Windows event type or zero address must be ignored safely
    assert flt.nativeEventFilter(b"xcb_generic_event_t", addr) == (False, 0)
    assert flt.nativeEventFilter(b"windows_generic_MSG", 0) == (False, 0)


def test_global_hotkey_manager_graceful_failure_when_register_hotkey_fails(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unregistered_ids: list[int] = []
    fake_user32_fail = SimpleNamespace(
        RegisterHotKey=lambda _hwnd, _id, _mods, _vk: 0,
        UnregisterHotKey=lambda _hwnd, hid: unregistered_ids.append(hid) or 1,
    )
    monkeypatch.setattr(GlobalHotkeyManager, "_get_user32", staticmethod(lambda: fake_user32_fail))

    mgr = GlobalHotkeyManager(hotkey_id=3)
    failed_msgs: list[str] = []
    mgr.registration_failed.connect(failed_msgs.append)

    ok, err = mgr.register("Ctrl+Alt+Space")
    assert ok is False
    assert err is not None and "Ctrl+Alt+Space" in err
    assert mgr.is_registered is False
    assert len(failed_msgs) == 1

    # Succeeds when RegisterHotKey returns 1 and unregisters cleanly
    fake_user32_ok = SimpleNamespace(
        RegisterHotKey=lambda _hwnd, _id, _mods, _vk: 1,
        UnregisterHotKey=lambda _hwnd, hid: unregistered_ids.append(hid) or 1,
    )
    monkeypatch.setattr(GlobalHotkeyManager, "_get_user32", staticmethod(lambda: fake_user32_ok))
    succeeded_keys: list[str] = []
    mgr.registration_succeeded.connect(succeeded_keys.append)

    ok2, err2 = mgr.register("Ctrl+Shift+F12")
    assert ok2 is True
    assert err2 is None
    assert mgr.is_registered is True
    assert succeeded_keys == ["Ctrl+Shift+F12"]

    mgr.unregister()
    mgr.remove_filter()
    assert mgr.is_registered is False
    assert unregistered_ids == [3]


def test_global_hotkey_manager_uses_windll_last_error_and_surfaces_win32_code(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windll_calls: list[tuple[str, bool]] = []

    def fake_register_hotkey(_hwnd, _hid, _mods, _vk):
        ctypes.set_last_error(1409)  # ERROR_HOTKEY_ALREADY_REGISTERED
        return 0

    fake_user32 = SimpleNamespace(
        RegisterHotKey=fake_register_hotkey,
        UnregisterHotKey=lambda _hwnd, _hid: 1,
    )

    def fake_windll(name: str, use_last_error: bool = False):
        windll_calls.append((name, use_last_error))
        return fake_user32

    monkeypatch.setattr("panda.gui.hotkey.sys.platform", "win32")
    monkeypatch.setattr("panda.gui.hotkey.ctypes.WinDLL", fake_windll)

    mgr = GlobalHotkeyManager(hotkey_id=5)
    ok, err = mgr.register("Ctrl+Alt+Space")
    assert windll_calls == [("user32", True)]
    assert ok is False
    assert err is not None and "código Win32 1409" in err



def test_tray_icon_menu_and_main_window_close_minimizes_to_tray(
    qapp: QApplication,
    panda_config: PandaConfig,
    db_manager: DatabaseManager,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
    confirmation_gate: ConfirmationGate,
) -> None:
    register_all_actions(registry, action_deps)
    orchestrator = PandaOrchestrator(
        config=panda_config,
        db=db_manager,
        settings_repo=settings_repo,
        apps_repo=apps_repo,
        sites_repo=sites_repo,
        routines_repo=routines_repo,
        history_repo=history_repo,
        registry=registry,
        confirmation_gate=confirmation_gate,
        audio_capture=BufferCapture(),
        stt_engine=MockSTTEngine(),
        tts_engine=NullTTSEngine(),
    )

    tray = PandaTrayIcon(orchestrator)
    window = MainWindow(orchestrator, tray_icon=tray, minimize_to_tray=True)
    try:
        actions_texts = [a.text() for a in tray.contextMenu().actions() if not a.isSeparator()]
        assert "Abrir Panda" in actions_texts
        assert "Ouvir Comando" in actions_texts
        assert any(t.startswith("Alternar Silencioso") for t in actions_texts)
        assert "Sair" in actions_texts

        # Toggling silent mode updates orchestrator and StatusView
        assert orchestrator.silent_mode is False
        tray.action_silent.trigger()
        qapp.processEvents()
        assert orchestrator.silent_mode is True
        assert window.status_view.silent_checkbox.isChecked() is True

        # Signals from tray open/listen/quit
        open_hits: list[bool] = []
        listen_hits: list[bool] = []
        quit_hits: list[bool] = []
        tray.open_requested.connect(lambda: open_hits.append(True))
        tray.listen_requested.connect(lambda: listen_hits.append(True))
        tray.quit_requested.connect(lambda: quit_hits.append(True))

        tray.action_open.trigger()
        tray.action_listen.trigger()
        qapp.processEvents()
        assert open_hits == [True]
        assert listen_hits == [True]

        # closeEvent with force_quit=False hides to tray instead of quitting
        window.show()
        qapp.processEvents()
        window.force_quit = False
        window.close()
        qapp.processEvents()
        assert window.isHidden() is True
        assert window._is_shut_down is False

        # Re-open from tray
        tray.action_open.trigger()
        qapp.processEvents()
        assert window.isHidden() is False
    finally:
        window.force_quit = True
        window.shutdown()
        window.close()
        tray.hide()
        qapp.processEvents()
