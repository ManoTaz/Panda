"""All desktop APIs are simulated. Never send keystrokes during tests."""

from types import SimpleNamespace

import pytest

from panda import desktop_input as d


@pytest.mark.parametrize("text,value", [
    ("pressione ctrl c", "Ctrl+C"), ("Aperte Ctrl + Shift + V.", "Ctrl+Shift+V"),
    ("tecle f 12", "F12"), ("pressione a tecla Enter", "Enter"),
    ("pressione seta para a esquerda", "Left"), ("pressione espaço", "Space"),
    ("pressione a", "A"), ("pressione sete", "7"), ("pressione Windows mais D", "Win+D"),
    ("pressione alt tab", "Alt+Tab"), ("pressione page down", "Page Down"),
])
def test_key(text, value):
    request = d.parse_input(text)
    assert request == d.InputRequest("shortcut", value)
    assert len(d._events(request)) == len(value.split("+")) * 2


@pytest.mark.parametrize("text", [
    "pressione ctrl c e ctrl v", "tecle Ctrl Ctrl A", "pressione F13", "pressione ctrl mais",
    "digite", "como pressionar ctrl c?", "pressione A B", "pressione windows + r e enter",
])
def test_no_sequences_or_implicit_commands(text):
    assert d.parse_input(text) is None


def test_unicode_without_enter():
    request = d.parse_input("Digite: Olá 🐼!")
    assert request == d.InputRequest("type", "Olá 🐼!")
    keys = [e.payload.key for e in d._events(request)]
    assert [k.flags for k in keys] == [4, 6] * 7
    assert all(k.vk == 0 for k in keys)
    assert b"".join(k.scan.to_bytes(2, "little") for k in keys[::2]) == request.value.encode("utf-16-le")


@pytest.mark.parametrize("value", ["", "x\r", "x\n", "x\t", "x"*4001])
def test_no_controls(value):
    with pytest.raises(RuntimeError):
        d._events(d.InputRequest("type", value))


@pytest.mark.parametrize("pid,title,exe,cls", [
    (42, "Editor", "app.exe", "App"), (10, "Editor", "pwsh.exe", "App"),
    (10, "Terminal", "app.exe", "App"), (10, "Editor", "app.exe", "ConsoleWindowClass"),
])
def test_filtered_targets(monkeypatch, pid, title, exe, cls):
    import win32gui
    import win32process
    monkeypatch.setattr(d.os, "getpid", lambda: 42)
    monkeypatch.setattr(win32gui, "GetForegroundWindow", lambda: 99)
    monkeypatch.setattr(win32gui, "IsWindowVisible", lambda _: True)
    monkeypatch.setattr(win32gui, "IsIconic", lambda _: False)
    monkeypatch.setattr(win32gui, "GetWindowText", lambda _: title)
    monkeypatch.setattr(win32gui, "GetClassName", lambda _: cls)
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda _: (1, pid))
    monkeypatch.setattr(d.psutil, "Process", lambda _: SimpleNamespace(name=lambda: exe))
    assert d.active_target() is None


def test_revalidate_and_release_reverse(monkeypatch):
    sent = []

    def send(n, events, size):
        sent.extend((e.payload.key.scan, e.payload.key.flags) for e in events)
        return n

    user = SimpleNamespace(GetAsyncKeyState=lambda _: 0, SendInput=send, MapVirtualKeyW=lambda vk, _: 46)
    monkeypatch.setattr(d.ct, "windll", SimpleNamespace(user32=user), raising=False)
    target = (1, 2, "Editor")
    monkeypatch.setattr(d, "active_target", lambda: target)
    request = d.InputRequest("shortcut", "Ctrl+C")
    with pytest.raises(RuntimeError):
        d.send_input(request, (1, 2, "Other"))
    assert not sent
    d.send_input(request, target)
    assert sent == [(29, 8), (46, 8), (46, 10), (29, 10)]
