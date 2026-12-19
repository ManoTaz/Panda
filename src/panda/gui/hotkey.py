"""Gerenciamento de atalho global no Windows via RegisterHotKey + QAbstractNativeEventFilter."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import sys
from typing import Any, Callable

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Signal

logger = logging.getLogger("panda.gui.hotkey")

WM_HOTKEY = 0x0312

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MODIFIER_MAP: dict[str, int] = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "super": MOD_WIN,
    "meta": MOD_WIN,
}

_KEY_MAP: dict[str, int] = {
    "space": 0x20,
    "espaco": 0x20,
    "espaço": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "pause": 0x13,
    "capslock": 0x14,
    "printscreen": 0x2C,
    "plus": 0xBB,
    "minus": 0xBD,
}

for _f in range(1, 25):
    _KEY_MAP[f"f{_f}"] = 0x70 + (_f - 1)


def parse_hotkey(hotkey_str: str) -> tuple[int, int]:
    """Converte uma string como 'Ctrl+Alt+Space' em `(modifiers, virtual_key)` Win32."""
    if not isinstance(hotkey_str, str) or not hotkey_str.strip():
        raise ValueError("O atalho global não pode ser vazio.")

    raw_parts = [part.strip() for part in hotkey_str.split("+")]
    if any(not part for part in raw_parts):
        raise ValueError(f"Formato de atalho inválido: '{hotkey_str}'.")

    modifiers = 0
    vk_code: int | None = None

    for part in raw_parts:
        lower = part.casefold()
        if lower in _MODIFIER_MAP:
            modifiers |= _MODIFIER_MAP[lower]
            continue

        if vk_code is not None:
            raise ValueError(
                f"Atalho '{hotkey_str}' contém mais de uma tecla principal ('{part}')."
            )

        if lower in _KEY_MAP:
            vk_code = _KEY_MAP[lower]
        elif len(part) == 1 and part.isascii() and part.isalnum():
            vk_code = ord(part.upper())
        else:
            raise ValueError(f"Tecla desconhecida no atalho '{hotkey_str}': '{part}'.")

    if vk_code is None:
        raise ValueError(f"Nenhuma tecla principal informada no atalho '{hotkey_str}'.")

    is_function_key = 0x70 <= vk_code <= 0x87
    if modifiers == 0 and not is_function_key:
        raise ValueError(
            f"O atalho '{hotkey_str}' deve incluir pelo menos um modificador (Ctrl, Alt, Shift ou Win)."
        )

    return modifiers, vk_code


class GlobalHotkeyFilter(QAbstractNativeEventFilter):
    """Filtro nativo Qt para interceptar mensagens Win32 WM_HOTKEY."""

    def __init__(
        self,
        hotkey_id: int,
        callback: Callable[[], None],
    ) -> None:
        super().__init__()
        self.hotkey_id = int(hotkey_id)
        self._callback = callback

    def nativeEventFilter(self, eventType: Any, message: Any) -> tuple[bool, int]:
        try:
            ev_bytes = bytes(eventType) if not isinstance(eventType, (bytes, bytearray)) else bytes(eventType)
        except Exception:
            ev_bytes = b""

        if ev_bytes not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return False, 0

        try:
            addr = int(message)
        except (TypeError, ValueError):
            return False, 0

        if addr <= 0:
            return False, 0

        try:
            msg = wintypes.MSG.from_address(addr)
        except (ValueError, OSError):
            return False, 0

        if int(msg.message) == WM_HOTKEY and int(msg.wParam) == self.hotkey_id:
            try:
                self._callback()
            except Exception as exc:
                logger.warning("Erro no callback de atalho global: %s", exc)
            return True, 0

        return False, 0


class GlobalHotkeyManager(QObject):
    """Gerencia o registro seguro de atalho global via Win32 RegisterHotKey."""

    hotkey_triggered = Signal()
    registration_failed = Signal(str)
    registration_succeeded = Signal(str)

    def __init__(
        self,
        hotkey_id: int = 1,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.hotkey_id = int(hotkey_id)
        self._registered = False
        self._current_hotkey: str | None = None
        self._last_error: str | None = None
        self._filter = GlobalHotkeyFilter(self.hotkey_id, self._on_hotkey_fired)
        self._installed_app: QCoreApplication | None = None

    @property
    def is_registered(self) -> bool:
        return self._registered

    @property
    def current_hotkey(self) -> str | None:
        return self._current_hotkey

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def _on_hotkey_fired(self) -> None:
        self.hotkey_triggered.emit()

    def install_filter(self, app: QCoreApplication | None = None) -> None:
        target_app = app or QCoreApplication.instance()
        if target_app is None:
            return
        if self._installed_app is target_app:
            return
        if self._installed_app is not None:
            self.remove_filter()
        target_app.installNativeEventFilter(self._filter)
        self._installed_app = target_app

    def remove_filter(self) -> None:
        if self._installed_app is not None:
            try:
                self._installed_app.removeNativeEventFilter(self._filter)
            except Exception:
                pass
            self._installed_app = None

    @staticmethod
    def _get_user32() -> Any | None:
        if sys.platform != "win32":
            return None
        win_dll = getattr(ctypes, "WinDLL", None)
        if win_dll is None:
            return None
        try:
            return win_dll("user32", use_last_error=True)
        except Exception:
            return None

    def register(self, hotkey_str: str) -> tuple[bool, str | None]:
        """Registra o atalho global no Windows sem abortar em caso de falha."""
        self.unregister()
        self._last_error = None

        try:
            modifiers, vk_code = parse_hotkey(hotkey_str)
        except ValueError as exc:
            err_msg = str(exc)
            self._last_error = err_msg
            self.registration_failed.emit(err_msg)
            return False, err_msg

        self.install_filter()
        user32 = self._get_user32()
        if user32 is None:
            err_msg = "API Win32 user32 indisponível neste ambiente."
            self._last_error = err_msg
            self.registration_failed.emit(err_msg)
            return False, err_msg

        try:
            ctypes.set_last_error(0)
            ok = bool(user32.RegisterHotKey(None, self.hotkey_id, modifiers | MOD_NOREPEAT, vk_code))
        except Exception as exc:
            err_msg = f"Falha ao registrar atalho '{hotkey_str}': {exc}"
            self._last_error = err_msg
            logger.warning(err_msg)
            self.registration_failed.emit(err_msg)
            return False, err_msg

        if not ok:
            win_err = ctypes.get_last_error()
            if win_err:
                detail = f"código Win32 {win_err}"
            else:
                detail = "atalho possivelmente já ocupado por outro aplicativo"
            err_msg = (
                f"Não foi possível registrar o atalho global '{hotkey_str}' ({detail}). "
                "Altere o atalho em Configurações de Voz e IA."
            )
            self._last_error = err_msg
            logger.warning(err_msg)
            self.registration_failed.emit(err_msg)
            return False, err_msg

        self._registered = True
        self._current_hotkey = hotkey_str.strip()
        self._last_error = None
        self.registration_succeeded.emit(self._current_hotkey)
        return True, None

    def unregister(self) -> None:
        """Remove o registro do atalho global caso esteja ativo."""
        if not self._registered:
            return
        user32 = self._get_user32()
        if user32 is not None:
            try:
                user32.UnregisterHotKey(None, self.hotkey_id)
            except Exception as exc:
                logger.debug("Erro ao desregistrar atalho global: %s", exc)
        self._registered = False

    def re_register(self, hotkey_str: str) -> tuple[bool, str | None]:
        """Re-registra o atalho global após alteração de configurações."""
        return self.register(hotkey_str)


__all__ = [
    "GlobalHotkeyFilter",
    "GlobalHotkeyManager",
    "MOD_ALT",
    "MOD_CONTROL",
    "MOD_NOREPEAT",
    "MOD_SHIFT",
    "MOD_WIN",
    "WM_HOTKEY",
    "parse_hotkey",
]
