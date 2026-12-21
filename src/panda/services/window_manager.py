"""Win32 window enumeration, focus, state control, and multi-monitor placement."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import os
import sys
from dataclasses import dataclass
from typing import Any

import psutil

logger = logging.getLogger("panda.services.window_manager")

SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOWMAXIMIZED = 3
SW_MAXIMIZE = SW_SHOWMAXIMIZED
SW_SHOW = 5
SW_MINIMIZE = 6
SW_RESTORE = 9

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000

DWMWA_CLOAKED = 14
MONITORINFOF_PRIMARY = 0x00000001
ENUM_CURRENT_SETTINGS = -1
CDS_UPDATEREGISTRY = 0x00000001
CDS_SET_PRIMARY = 0x00000010
CDS_NORESET = 0x10000000
DISP_CHANGE_SUCCESSFUL = 0
DM_POSITION = 0x00000020

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HMONITOR,
    wintypes.HDC,
    ctypes.POINTER(wintypes.RECT),
    wintypes.LPARAM,
)


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", ctypes.c_wchar * 32),
    ]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]


@dataclass(slots=True)
class MonitorInfo:
    """Metadados de um monitor conectado (índice determinístico 1-based)."""

    index: int
    handle: int
    left: int
    top: int
    right: int
    bottom: int
    work_left: int
    work_top: int
    work_right: int
    work_bottom: int
    is_primary: bool = False
    device_name: str = ""

    @property
    def width(self) -> int:
        return max(1, self.right - self.left)

    @property
    def height(self) -> int:
        return max(1, self.bottom - self.top)

    @property
    def work_width(self) -> int:
        return max(1, self.work_right - self.work_left)

    @property
    def work_height(self) -> int:
        return max(1, self.work_bottom - self.work_top)


@dataclass(slots=True)
class WindowInfo:
    """Metadados de uma janela de nível superior no Windows."""

    hwnd: int
    title: str
    pid: int
    process_name: str
    is_visible: bool = True
    is_minimized: bool = False
    is_maximized: bool = False
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)


def _configure_win32_prototypes(
    user32: Any,
    kernel32: Any,
    dwmapi: Any,
) -> None:
    """Configura `argtypes` e `restype` explícitos para handles 64-bit Win32."""
    if user32 is not None:
        user32_sigs: dict[str, tuple[list[Any], Any]] = {
            "EnumWindows": ([_WNDENUMPROC, wintypes.LPARAM], wintypes.BOOL),
            "IsWindowVisible": ([wintypes.HWND], wintypes.BOOL),
            "GetWindowLongW": ([wintypes.HWND, ctypes.c_int], wintypes.LONG),
            "GetWindowTextLengthW": ([wintypes.HWND], ctypes.c_int),
            "GetWindowTextW": ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            "GetWindowThreadProcessId": (
                [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)],
                wintypes.DWORD,
            ),
            "GetWindowRect": ([wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
            "IsIconic": ([wintypes.HWND], wintypes.BOOL),
            "IsZoomed": ([wintypes.HWND], wintypes.BOOL),
            "GetForegroundWindow": ([], wintypes.HWND),
            "EnumDisplayMonitors": (
                [
                    wintypes.HDC,
                    ctypes.POINTER(wintypes.RECT),
                    _MONITORENUMPROC,
                    wintypes.LPARAM,
                ],
                wintypes.BOOL,
            ),
            "GetMonitorInfoW": (
                [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)],
                wintypes.BOOL,
            ),
            "ShowWindow": ([wintypes.HWND, ctypes.c_int], wintypes.BOOL),
            "SetForegroundWindow": ([wintypes.HWND], wintypes.BOOL),
            "BringWindowToTop": ([wintypes.HWND], wintypes.BOOL),
            "AttachThreadInput": (
                [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL],
                wintypes.BOOL,
            ),
            "GetWindowPlacement": (
                [wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT)],
                wintypes.BOOL,
            ),
            "SetWindowPos": (
                [
                    wintypes.HWND,
                    wintypes.HWND,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    wintypes.UINT,
                ],
                wintypes.BOOL,
            ),
        }
        for name, (argtypes, restype) in user32_sigs.items():
            fn = getattr(user32, name, None)
            if fn is not None:
                fn.argtypes = argtypes
                fn.restype = restype

    if kernel32 is not None:
        fn = getattr(kernel32, "GetCurrentThreadId", None)
        if fn is not None:
            fn.argtypes = []
            fn.restype = wintypes.DWORD

    if dwmapi is not None:
        fn = getattr(dwmapi, "DwmGetWindowAttribute", None)
        if fn is not None:
            fn.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            fn.restype = ctypes.c_long


if sys.platform == "win32":
    class _POINTL(ctypes.Structure):
        _fields_ = [
            ("x", wintypes.LONG),
            ("y", wintypes.LONG),
        ]

    class _DEVMODEW(ctypes.Structure):
        _fields_ = [
            ("dmDeviceName", wintypes.WCHAR * 32),
            ("dmSpecVersion", wintypes.WORD),
            ("dmDriverVersion", wintypes.WORD),
            ("dmSize", wintypes.WORD),
            ("dmDriverExtra", wintypes.WORD),
            ("dmFields", wintypes.DWORD),
            ("dmPosition", _POINTL),
            ("dmDisplayOrientation", wintypes.DWORD),
            ("dmDisplayFixedOutput", wintypes.DWORD),
            ("dmColor", wintypes.SHORT),
            ("dmDuplex", wintypes.SHORT),
            ("dmYResolution", wintypes.SHORT),
            ("dmTTOption", wintypes.SHORT),
            ("dmCollate", wintypes.SHORT),
            ("dmFormName", wintypes.WCHAR * 32),
            ("dmLogPixels", wintypes.WORD),
            ("dmBitsPerPel", wintypes.DWORD),
            ("dmPelsWidth", wintypes.DWORD),
            ("dmPelsHeight", wintypes.DWORD),
            ("dmDisplayFlags", wintypes.DWORD),
            ("dmDisplayFrequency", wintypes.DWORD),
            ("dmICMMethod", wintypes.DWORD),
            ("dmICMIntent", wintypes.DWORD),
            ("dmMediaType", wintypes.DWORD),
            ("dmDitherType", wintypes.DWORD),
            ("dmReserved1", wintypes.DWORD),
            ("dmReserved2", wintypes.DWORD),
            ("dmPanningWidth", wintypes.DWORD),
            ("dmPanningHeight", wintypes.DWORD),
        ]


def compute_primary_monitor_positions(
    monitors: list[MonitorInfo],
    target_index: int,
) -> list[tuple[MonitorInfo, int, int, bool]]:
    """Recalcula coordenadas `(x, y)` para que `target_index` fique em `(0, 0)`."""
    target = next((m for m in monitors if m.index == target_index), None)
    if target is None:
        raise ValueError(f"Monitor {target_index} não encontrado.")
    offset_x, offset_y = int(target.left), int(target.top)
    return [
        (m, int(m.left) - offset_x, int(m.top) - offset_y, m.index == target_index)
        for m in monitors
    ]


class Win32WindowManager:
    """Gerenciador de janelas e monitores via APIs nativas Win32 (`user32` / `dwmapi`)."""

    def __init__(self, *, own_pid: int | None = None) -> None:
        self._own_pid = own_pid if own_pid is not None else os.getpid()
        self._user32 = getattr(ctypes, "windll", None).user32 if os.name == "nt" else None
        self._kernel32 = getattr(ctypes, "windll", None).kernel32 if os.name == "nt" else None
        if os.name == "nt":
            try:
                self._dwmapi = ctypes.windll.dwmapi
            except Exception:
                self._dwmapi = None
        else:
            self._dwmapi = None
        _configure_win32_prototypes(self._user32, self._kernel32, self._dwmapi)

    def _is_window_cloaked(self, hwnd: int) -> bool:
        if self._dwmapi is None:
            return False
        cloaked = ctypes.c_int(0)
        try:
            hr = self._dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(hwnd),
                wintypes.DWORD(DWMWA_CLOAKED),
                ctypes.byref(cloaked),
                ctypes.sizeof(cloaked),
            )
            return hr == 0 and cloaked.value != 0
        except Exception:
            return False

    @staticmethod
    def _resolve_process_name(pid: int, cache: dict[int, str]) -> str:
        if pid in cache:
            return cache[pid]
        name = ""
        try:
            name = psutil.Process(pid).name()
        except psutil.Error:
            name = ""
        cache[pid] = name
        return name

    def list_windows(self, *, exclude_pid: int | None = None) -> list[WindowInfo]:
        """Lista janelas visíveis de nível superior em ordem Z, ignorando janelas ocultas/cloaked."""
        if self._user32 is None:
            return []

        user32 = self._user32
        windows: list[WindowInfo] = []
        proc_cache: dict[int, str] = {}

        def callback(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            if self._is_window_cloaked(hwnd):
                return True

            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
                return True

            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True

            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True

            pid_val = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            pid = int(pid_val.value)
            if exclude_pid is not None and pid == exclude_pid:
                return True

            rect_struct = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect_struct)):
                rect = (
                    int(rect_struct.left),
                    int(rect_struct.top),
                    int(rect_struct.right),
                    int(rect_struct.bottom),
                )
            else:
                rect = (0, 0, 0, 0)

            windows.append(
                WindowInfo(
                    hwnd=int(hwnd),
                    title=title,
                    pid=pid,
                    process_name=self._resolve_process_name(pid, proc_cache),
                    is_visible=True,
                    is_minimized=bool(user32.IsIconic(hwnd)),
                    is_maximized=bool(user32.IsZoomed(hwnd)),
                    rect=rect,
                )
            )
            return True

        cb = _WNDENUMPROC(callback)
        user32.EnumWindows(cb, 0)
        return windows

    def get_foreground_window(self) -> int | None:
        """Retorna o HWND da janela atualmente em primeiro plano."""
        if self._user32 is None:
            return None
        hwnd = int(self._user32.GetForegroundWindow() or 0)
        return hwnd if hwnd else None

    def get_window_pid(self, hwnd: int) -> int | None:
        if self._user32 is None:
            return None
        pid_val = wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        return int(pid_val.value) if pid_val.value else None

    def list_monitors(self) -> list[MonitorInfo]:
        """Lista monitores ordenados deterministicamente por `(left, top)` e indexados a partir de 1."""
        if self._user32 is None:
            return []

        user32 = self._user32
        raw_monitors: list[MonitorInfo] = []

        def callback(hmonitor: int, _hdc: int, _rect: Any, _lparam: int) -> bool:
            info = _MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                raw_monitors.append(
                    MonitorInfo(
                        index=0,
                        handle=int(hmonitor),
                        left=int(info.rcMonitor.left),
                        top=int(info.rcMonitor.top),
                        right=int(info.rcMonitor.right),
                        bottom=int(info.rcMonitor.bottom),
                        work_left=int(info.rcWork.left),
                        work_top=int(info.rcWork.top),
                        work_right=int(info.rcWork.right),
                        work_bottom=int(info.rcWork.bottom),
                        is_primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
                        device_name=str(info.szDevice or ""),
                    )
                )
            return True

        cb = _MONITORENUMPROC(callback)
        user32.EnumDisplayMonitors(None, None, cb, 0)

        raw_monitors.sort(key=lambda m: (m.left, m.top, m.right, m.bottom))
        for idx, mon in enumerate(raw_monitors, start=1):
            mon.index = idx
        return raw_monitors

    def set_primary_monitor(
        self,
        monitor_index: int,
        *,
        change_display_settings: Any = None,
        enum_display_settings: Any = None,
    ) -> tuple[bool, str]:
        """Define o monitor `monitor_index` (1..N) como principal via Win32 sem UAC."""
        if monitor_index < 1:
            return False, f"Índice de monitor inválido: {monitor_index}."

        monitors = self.list_monitors()
        if not monitors:
            return False, "Não foi possível listar os monitores ativos."

        target = next((m for m in monitors if m.index == monitor_index), None)
        if target is None:
            return False, f"Monitor {monitor_index} não encontrado (monitores ativos: 1 a {len(monitors)})."

        if target.is_primary:
            return True, "Esse monitor já é o principal."

        if sys.platform != "win32" and (change_display_settings is None or enum_display_settings is None):
            return False, "Troca de monitor principal disponível apenas no Windows."

        if self._user32 is None and (change_display_settings is None or enum_display_settings is None):
            return False, "API Win32 (user32.dll) indisponível neste ambiente."

        enum_fn = enum_display_settings or self._user32.EnumDisplaySettingsW
        change_fn = change_display_settings or self._user32.ChangeDisplaySettingsExW

        try:
            plan = compute_primary_monitor_positions(monitors, monitor_index)
            for mon, new_x, new_y, is_new_primary in plan:
                if not mon.device_name:
                    return False, f"Monitor {mon.index} não possui nome de dispositivo válido."
                dm = _DEVMODEW()
                dm.dmSize = ctypes.sizeof(_DEVMODEW)
                if not enum_fn(mon.device_name, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
                    return False, f"Não foi possível ler as configurações do monitor {mon.index}."
                dm.dmPosition.x = int(new_x)
                dm.dmPosition.y = int(new_y)
                dm.dmFields |= DM_POSITION
                flags = CDS_UPDATEREGISTRY | CDS_NORESET
                if is_new_primary:
                    flags |= CDS_SET_PRIMARY
                rc = int(change_fn(mon.device_name, ctypes.byref(dm), None, flags, None))
                if rc != DISP_CHANGE_SUCCESSFUL:
                    return False, (
                        f"Falha ao preparar monitor {mon.index} como "
                        f"{'principal' if is_new_primary else 'secundário'} (código {rc})."
                    )

            final_rc = int(change_fn(None, None, None, 0, None))
            if final_rc != DISP_CHANGE_SUCCESSFUL:
                return False, f"Falha ao aplicar a troca de monitor principal (código {final_rc})."
        except OSError as exc:
            return False, f"Erro do Windows ao trocar monitor principal: {exc}"
        except Exception as exc:
            return False, f"Não foi possível trocar o monitor principal: {exc}"

        return True, f"Monitor {monitor_index} definido como principal."

    def minimize_window(self, hwnd: int) -> bool:
        if self._user32 is None:
            return False
        self._user32.ShowWindow(hwnd, SW_MINIMIZE)
        return True

    def maximize_window(self, hwnd: int) -> bool:
        if self._user32 is None:
            return False
        self._user32.ShowWindow(hwnd, SW_MAXIMIZE)
        return True

    def restore_window(self, hwnd: int) -> bool:
        if self._user32 is None:
            return False
        self._user32.ShowWindow(hwnd, SW_RESTORE)
        return True

    def focus_window(self, hwnd: int) -> bool:
        """Traz a janela para o primeiro plano contornando bloqueios comuns de foco do Windows."""
        if self._user32 is None:
            return False
        user32 = self._user32

        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)

        if user32.SetForegroundWindow(hwnd):
            return True

        fg_hwnd = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        target_tid = user32.GetWindowThreadProcessId(hwnd, None)
        current_tid = self._kernel32.GetCurrentThreadId() if self._kernel32 else 0

        attached_fg = False
        attached_target = False
        try:
            if fg_tid and current_tid and fg_tid != current_tid:
                attached_fg = bool(user32.AttachThreadInput(current_tid, fg_tid, True))
            if target_tid and current_tid and target_tid != current_tid:
                attached_target = bool(user32.AttachThreadInput(current_tid, target_tid, True))

            user32.BringWindowToTop(hwnd)
            if user32.SetForegroundWindow(hwnd):
                return True
        finally:
            if attached_target and target_tid and current_tid:
                user32.AttachThreadInput(current_tid, target_tid, False)
            if attached_fg and fg_tid and current_tid:
                user32.AttachThreadInput(current_tid, fg_tid, False)

        # Fallback clássico minimizar + restaurar quando SetForegroundWindow for bloqueado
        user32.ShowWindow(hwnd, SW_MINIMIZE)
        user32.ShowWindow(hwnd, SW_RESTORE)
        return bool(user32.SetForegroundWindow(hwnd)) or int(user32.GetForegroundWindow() or 0) == hwnd

    def is_window_maximized(self, hwnd: int) -> bool:
        if self._user32 is None:
            return False
        if self._user32.IsZoomed(hwnd):
            return True
        placement = _WINDOWPLACEMENT()
        placement.length = ctypes.sizeof(_WINDOWPLACEMENT)
        if self._user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
            return placement.showCmd == SW_SHOWMAXIMIZED
        return False

    def move_window_to_monitor(self, hwnd: int, monitor_index: int) -> MonitorInfo:
        """Move uma janela para o monitor 1-based, restaurando antes e re-maximizando se necessário."""
        monitors = self.list_monitors()
        if not monitors:
            raise RuntimeError("Nenhum monitor detectado.")
        if monitor_index < 1 or monitor_index > len(monitors):
            raise ValueError(
                f"Índice de monitor inválido: {monitor_index}. Monitores disponíveis: 1 a {len(monitors)}."
            )

        target = monitors[monitor_index - 1]
        if self._user32 is None:
            raise RuntimeError("API Win32 indisponível.")
        user32 = self._user32

        was_maximized = self.is_window_maximized(hwnd)
        was_minimized = bool(user32.IsIconic(hwnd))
        if was_maximized or was_minimized:
            user32.ShowWindow(hwnd, SW_RESTORE)

        rect = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            cur_w = max(200, int(rect.right - rect.left))
            cur_h = max(150, int(rect.bottom - rect.top))
        else:
            cur_w = min(800, target.work_width)
            cur_h = min(600, target.work_height)

        new_w = min(cur_w, target.work_width)
        new_h = min(cur_h, target.work_height)
        new_x = target.work_left + max(0, (target.work_width - new_w) // 2)
        new_y = target.work_top + max(0, (target.work_height - new_h) // 2)

        user32.SetWindowPos(
            hwnd,
            0,
            int(new_x),
            int(new_y),
            int(new_w),
            int(new_h),
            SWP_NOZORDER | SWP_NOACTIVATE,
        )

        if was_maximized:
            user32.ShowWindow(hwnd, SW_MAXIMIZE)

        return target


def set_primary_monitor(monitor_index: int) -> tuple[bool, str]:
    """Atalho de módulo para trocar o monitor principal via `Win32WindowManager`."""
    return Win32WindowManager().set_primary_monitor(monitor_index)
