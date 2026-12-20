"""Foreground-only text editing. Never synthesize Enter or move focus."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from contextlib import contextmanager
from dataclasses import dataclass
import re
import time

from panda import desktop_input as keyboard


@dataclass(frozen=True)
class Target:
    window: keyboard.Target
    focus: int
    flutter: bool = False
    native_edit: bool = False

    @property
    def title(self):
        return self.window[2]


class _GuiInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD), ("active", wt.HWND),
                ("focus", wt.HWND), ("capture", wt.HWND), ("menu", wt.HWND),
                ("move", wt.HWND), ("caret", wt.HWND), ("rect", wt.RECT)]


def target() -> Target:
    import win32gui

    window = keyboard.active_target()
    info = _GuiInfo()
    info.size = ct.sizeof(info)
    if (not window or not ct.windll.user32.GetGUIThreadInfo(0, ct.byref(info))
            or info.active != window[0] or not info.focus or info.flags & 0x1e):
        raise RuntimeError("Coloque o cursor no editor de texto e tente novamente.")
    try:
        name = win32gui.GetClassName(info.focus).lower()
        style = win32gui.GetWindowLong(info.focus, -16)
    except win32gui.error as exc:
        raise RuntimeError("Não consegui verificar o campo em foco.") from exc
    if (("edit" in name and style & 0x20) or
            re.search(r"password|senha|terminal|console|putty|mintty", name, re.I) or
            re.search(r"\b(?:senha|password|passphrase)\b", window[2], re.I)):
        raise RuntimeError("Não posso escrever em campos de senha ou terminais.")
    return Target(window, info.focus, "flutter" in name, name == "edit")


def _check(expected):
    if target() != expected:
        raise RuntimeError("O campo ou a janela mudou. Cancelei a escrita.")


@contextmanager
def _open(cb):
    for _ in range(25):
        try:
            cb.OpenClipboard()
            break
        except cb.error:
            time.sleep(.02)
    else:
        raise RuntimeError("A área de transferência está ocupada.")
    try:
        yield
    finally:
        cb.CloseClipboard()


def _snapshot(cb):
    # Only clone known HGLOBAL formats. Other handles may refer to live objects.
    safe = {cb.CF_TEXT, cb.CF_UNICODETEXT, cb.CF_OEMTEXT, cb.CF_LOCALE,
            cb.CF_DIB, cb.CF_DIBV5, cb.CF_HDROP}
    data = {}
    fmt = 0
    while fmt := cb.EnumClipboardFormats(fmt):
        if fmt == cb.CF_BITMAP and cb.IsClipboardFormatAvailable(cb.CF_DIB):
            continue
        if fmt not in safe and fmt < 0xc000:
            raise RuntimeError("Não consigo preservar esse formato da área de transferência.")
        handle = cb.GetClipboardDataHandle(fmt)
        data[fmt] = cb.GetGlobalMemory(handle)
        if not data[fmt] or sum(map(len, data.values())) > 32_000_000:
            raise RuntimeError("Não consegui preservar a área de transferência.")
    return data


def _restore(cb, data):
    cb.EmptyClipboard()
    for fmt, value in data.items():
        cb.SetClipboardData(fmt, value)


def _send(expected, kind, value):
    _check(expected)
    keyboard.send_input(keyboard.InputRequest(kind, value), expected.window)


def _matches(cb, text):
    return (cb.IsClipboardFormatAvailable(cb.CF_UNICODETEXT)
            and cb.GetClipboardData(cb.CF_UNICODETEXT) == text)


def _paste(expected, cb, text):
    # Windows can increment the sequence on CloseClipboard, even for our own write.
    for _ in range(3):
        _check(expected)
        with _open(cb):
            backup = _snapshot(cb)
            try:
                cb.EmptyClipboard()
                cb.SetClipboardText(text, cb.CF_UNICODETEXT)
                for name in ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard"):
                    cb.SetClipboardData(cb.RegisterClipboardFormat(name), bytes(4))
            except Exception:
                _restore(cb, backup)
                raise
        try:
            with _open(cb):
                if not _matches(cb, text):
                    # A different copy won the race. Preserve it on the next attempt.
                    continue
            _send(expected, "shortcut", "Ctrl+V")
            time.sleep(1.0 if expected.flutter else .35)
            return
        finally:
            with _open(cb):
                if _matches(cb, text):
                    _restore(cb, backup)
    raise RuntimeError("Outro aplicativo está substituindo o texto antes da colagem.")


def _transfer(expected, paste=None):
    import win32clipboard as cb
    import win32process

    if paste is not None:
        return _paste(expected, cb, paste)
    changed = None
    try:
        _check(expected)
        with _open(cb):
            backup = _snapshot(cb)
            before = cb.GetClipboardSequenceNumber()
        _send(expected, "shortcut", "Ctrl+C")
        # Flutter may publish a selection asynchronously. Never issue a second
        # Ctrl+C or accept data from a different application.
        for _ in range(125 if expected.flutter else 50):
            time.sleep(.02)
            if cb.GetClipboardSequenceNumber() != before:
                break
        else:
            raise RuntimeError("Selecione o trecho desejado no editor e tente novamente.")
        _check(expected)
        with _open(cb):
            owner = cb.GetClipboardOwner()
            if not owner or win32process.GetWindowThreadProcessId(owner)[1] != expected.window[1]:
                raise RuntimeError("Não consegui confirmar a origem da seleção.")
            changed = cb.GetClipboardSequenceNumber()
            if not cb.IsClipboardFormatAvailable(cb.CF_UNICODETEXT):
                raise RuntimeError("Selecione um trecho de texto.")
            value = cb.GetClipboardData(cb.CF_UNICODETEXT)
            changed = cb.GetClipboardSequenceNumber()
        _check(expected)
        if not value.strip() or len(value) > 32000:
            raise RuntimeError("Selecione de 1 a 32 mil caracteres.")
        return value
    finally:
        if changed is not None:
            with _open(cb):
                if cb.GetClipboardSequenceNumber() == changed:
                    _restore(cb, backup)


def _clipboard(expected, paste=None):
    try:
        return _transfer(expected, paste)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("Falha na área de transferência. Confira o editor antes de repetir.") from exc


def _edit_state(field):
    """Bounded, transient UTF-16 snapshot for standard Win32 EDIT controls."""
    import win32process
    if win32process.GetWindowThreadProcessId(field.focus)[1] != field.window[1]:
        return None

    def message(code, size=0, data=0):
        result = ct.c_size_t()
        ok = ct.windll.user32.SendMessageTimeoutW(
            wt.HWND(field.focus), code, wt.WPARAM(size), wt.LPARAM(data),
            0x22, 120, ct.byref(result))  # abort hung windows or destroyed controls
        if not ok:
            raise OSError
        return result.value

    try:
        length = message(0x000E)  # WM_GETTEXTLENGTH
        if length > 60_000:
            return None
        buffer = ct.create_unicode_buffer(length + 2)
        if message(0x000D, length + 2, ct.addressof(buffer)) != length:
            return None
        selection = message(0x00B0)  # EM_GETSEL, offsets in UTF-16 units
        start, end = selection & 65535, selection >> 16
        if start <= end <= length and message(0x000E) == length:
            return ct.string_at(buffer, length * 2), start * 2, end * 2
    except OSError:
        pass
    return None


def read_selection(target: Target) -> str:
    if target.native_edit:
        _check(target)
        state = _edit_state(target)
        if state is not None:
            data, start, end = state
            value = data[start:end].decode("utf-16-le", errors="replace")
            if not value.strip() or len(value) > 16000:
                raise RuntimeError("Selecione um trecho de até 16 mil caracteres.")
            return value
    return _clipboard(target)


def insert(target: Target, text: str, original: str = "") -> bool | None:
    if not text.strip() or len(text) > 32000 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", text):
        raise RuntimeError("O texto é inválido ou ultrapassa 32 mil caracteres.")
    _check(target)
    before = _edit_state(target) if target.native_edit else None
    if before is not None:
        data, start, end = before
        if original and data[start:end] != original.encode("utf-16-le"):
            raise RuntimeError("A seleção mudou. Cancelei a substituição.")
    elif original and read_selection(target) != original:
        raise RuntimeError("A seleção mudou. Cancelei a substituição.")
    normalized = re.sub(r"\r\n?|\n", "\r\n", text)
    if not target.flutter and len(text) <= 160 and not re.search(r"[\r\n\t\u2028\u2029]", text):
        _send(target, "type", text)
    else:
        _clipboard(target, normalized)
    if before is None:
        return None
    expected = data[:start] + normalized.encode("utf-16-le") + data[end:]
    for _ in range(8):
        time.sleep(.05)
        try:
            _check(target)
        except RuntimeError:
            return None
        after = _edit_state(target)
        if after is None:
            return None
        if after[0] == expected:
            return True
    if after[0] == data:
        raise RuntimeError("O campo não mudou após a escrita. Confira o editor.")
    return None
