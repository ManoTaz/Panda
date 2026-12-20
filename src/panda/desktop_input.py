"""Explicit keyboard requests for a confirmed, still-focused Windows target."""

from __future__ import annotations

import ctypes as ct
import os
import re
import unicodedata
from ctypes import wintypes as wt
from dataclasses import dataclass
from typing import Literal

import psutil


@dataclass(frozen=True)
class InputRequest:
    kind: Literal["type", "shortcut"]
    value: str


Target = tuple[int, int, str]
_KEYS = {
    "Backspace": 0x08, "Tab": 0x09, "Enter": 0x0D, "Shift": 0x10,
    "Ctrl": 0x11, "Alt": 0x12, "Esc": 0x1B, "Space": 0x20,
    "Page Up": 0x21, "Page Down": 0x22, "End": 0x23, "Home": 0x24,
    "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28, "Delete": 0x2E,
}
_KEYS.update({"Win": 0x5B, "Insert": 0x2D, "Caps Lock": 0x14, "Print Screen": 0x2C})
_KEYS.update({f"F{i}": 0x6F+i for i in range(1, 13)})
_KEYS.update({c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
_MODIFIERS = {"Shift", "Ctrl", "Alt", "Win"}
_NAMES = {key.lower(): key for key in _KEYS}
_ALIASES = {
    "control": "ctrl", "controle": "ctrl", "escape": "esc", "espaco": "space",
    "esquerda": "left", "direita": "right", "cima": "up", "baixo": "down",
    "del": "delete", "tabulacao": "tab", "inicio": "home", "fim": "end",
    "retorno": "enter", "back space": "backspace", "barra de espaco": "space",
    "pagina acima": "page up", "pagina abaixo": "page down",
    "windows": "win", "esqueipe": "esc", "ef": "f", "efe": "f",
    "dez": "10", "onze": "11", "doze": "12",
    "zero": "0", "um": "1", "dois": "2", "tres": "3", "quatro": "4",
    "cinco": "5", "seis": "6", "sete": "7", "oito": "8", "nove": "9",
}
_TERMINALS = {
    "cmd.exe", "conhost.exe", "openconsole.exe", "powershell.exe", "powershell_ise.exe",
    "pwsh.exe", "windowsterminal.exe", "wt.exe", "wsl.exe", "mintty.exe", "bash.exe",
    "putty.exe", "wezterm-gui.exe", "alacritty.exe", "hyper.exe", "tabby.exe",
    "conemu.exe", "conemu64.exe", "cmder.exe", "kitty.exe", "git-bash.exe",
}
_TERMINAL_TITLE = re.compile(
    r"\b(?:terminal|powershell|pwsh|cmd(?:\.exe)?|prompt de comando(?:s)?|"
    r"command prompt|bash|wsl|ssh|console|python shell|repl)\b", re.I,
)


def parse_input(text: str) -> InputRequest | None:
    """Recognize only direct commands. Preserve dictated case and punctuation."""
    match = re.fullmatch(
        r"(?:digite|digita|escreva|escreve)(?:[ \t]*:[ \t]*|[ \t]+)(.+)",
        text.strip(), re.I | re.S,
    )
    if match:
        return InputRequest("type", match[1])
    normalized = unicodedata.normalize("NFKD", text.strip().casefold())
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    match = re.fullmatch(
        r"(?:(?:pode|poderia) +)?(?:pressione|pressiona|pressionar|aperte|aperta|apertar|tecle|use o atalho) +"
        r"(?:(?:a tecla|as teclas|o atalho|a combinacao(?: de teclas)?) +)?(.+?)\s*[.!?]?", normalized,
    )
    if not match:
        return None
    keys = re.sub(r"\bseta (?:para |pra )?(?:a )?", "", match[1]).strip()
    keys = re.sub(r"\bmais\b", "+", keys)
    if re.search(r"^\+|\+\s*\+|\+$", keys):
        return None
    keys = keys.replace("+", " ")
    keys = " ".join(keys.split())
    for alias, name in _ALIASES.items():
        keys = re.sub(rf"\b{alias}\b", name, keys)
    keys = re.sub(r"\bf (\d{1,2})\b", r"f\1", keys)
    mods = []
    while keys not in _NAMES:
        first, _, keys = keys.partition(" ")
        mod = _NAMES.get(first)
        if mod not in _MODIFIERS or mod in mods:
            return None
        mods.append(mod)
    key = _NAMES[keys]
    if mods and key in _MODIFIERS:
        return None
    return InputRequest("shortcut", "+".join([*mods, key]))


def active_target() -> Target | None:
    """Fail closed if the foreground identity or process cannot be inspected."""
    import win32gui
    import win32process

    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            return None
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if not pid or pid == os.getpid():
            return None
        title = win32gui.GetWindowText(hwnd)
        cls = win32gui.GetClassName(hwnd).casefold()
        if not title or cls in {
            "consolewindowclass", "cascadia_hosting_window_class", "virtualconsoleclass",
            "mintty", "putty", "progman", "workerw", "shell_traywnd",
        } or _TERMINAL_TITLE.search(title) or psutil.Process(pid).name().casefold() in _TERMINALS:
            return None
        # Notepad adds a leading star after the first edit.
        return (hwnd, pid, title.lstrip("* ")) if hwnd == win32gui.GetForegroundWindow() else None
    except (OSError, psutil.Error, win32gui.error):
        return None


class _Keyboard(ct.Structure):
    _fields_ = [("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("extra", ct.c_size_t)]


class _Mouse(ct.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG), ("data", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", ct.c_size_t)]


class _Payload(ct.Union):
    # INPUT must include space for MOUSEINPUT even when sending only keys.
    _fields_ = [("key", _Keyboard), ("mouse", _Mouse)]


class _Input(ct.Structure):
    _fields_ = [("type", wt.DWORD), ("payload", _Payload)]


def _event(key: int, scan: int, flags: int) -> _Input:
    return _Input(1, _Payload(key=_Keyboard(key, scan, flags, 0, 0)))


def _events(request: InputRequest) -> list[_Input]:
    if request.kind == "type":
        value = request.value
        if not value or len(value) > 4000 or any(
            unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in value
        ):
            raise RuntimeError("Use uma única linha de texto com até 4000 caracteres.")
        units = value.encode("utf-16-le")
        return [_event(0, units[i] | units[i+1] << 8, flag)
                for i in range(0, len(units), 2) for flag in (4, 6)]
    if request.kind != "shortcut" or parse_input("pressione " + request.value) != request:
        raise RuntimeError("Atalho não permitido.")
    if request.value in {"Ctrl+C", "Ctrl+V"}:
        # Flutter distinguishes physical keys by scan code. Sending only VK leaves
        # both Ctrl and the letter at scan 0 in its Windows event stream.
        letter = ct.windll.user32.MapVirtualKeyW(_KEYS[request.value[-1]], 0)
        if not letter:
            raise RuntimeError("Não consegui mapear o atalho no teclado ativo.")
        return [_event(0, scan, 8 | flag) for scan, flag in
                ((0x1D, 0), (letter, 0), (letter, 2), (0x1D, 2))]
    keys = [_KEYS[k] for k in request.value.split("+")]
    return [_event(vk, 0, flag | int(0x21 <= vk <= 0x28 or vk in {0x2C, 0x2D, 0x2E, 0x5B}))
            for group, flag in ((keys, 0), (reversed(keys), 2)) for vk in group]


def send_input(request: InputRequest, target: Target | None) -> None:
    """Submit one batch, without clipboard, activation or implicit Enter."""
    events = _events(request)
    batch = (_Input * len(events))(*events)
    user = ct.windll.user32
    if any(user.GetAsyncKeyState(key) & 0x8000 for key in (16, 17, 18, 91, 92)):
        raise RuntimeError("Solte as teclas modificadoras e tente novamente.")
    if not target or active_target() != target:
        raise RuntimeError("A janela mudou ou não permite entrada. Nada foi enviado.")
    if user.SendInput(len(batch), batch, ct.sizeof(_Input)) != len(batch):
        raise RuntimeError("O Windows não concluiu a entrada. Verifique a janela antes de repetir.")
