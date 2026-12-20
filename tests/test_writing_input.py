import sys
from unittest.mock import Mock

import pytest

from panda import writing_input as w

T = w.Target((1, 2, "Editor"), 3)


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setattr(w, "target", lambda: T)
    send = Mock()
    monkeypatch.setattr(w.keyboard, "send_input", send)
    cb = Mock(CF_UNICODETEXT=13)
    cb.GetClipboardSequenceNumber.return_value = 2
    cb.GetClipboardData.return_value = "Olá\r\nMundo"
    monkeypatch.setitem(sys.modules, "win32clipboard", cb)
    monkeypatch.setitem(sys.modules, "win32process", Mock(GetWindowThreadProcessId=lambda h: (1, 2)))
    monkeypatch.setattr(w, "_snapshot", lambda c: {13: b"old"})
    monkeypatch.setattr(w, "time", Mock())
    return cb, send


def test_selected_text(desktop):
    cb, send = desktop
    cb.GetClipboardSequenceNumber.side_effect = [1, 2, 2, 2, 2]
    cb.GetClipboardData.return_value = "Olá"
    assert w.read_selection(T) == "Olá"
    send.assert_called_once_with(w.keyboard.InputRequest("shortcut", "Ctrl+C"), T.window)
    cb.SetClipboardData.assert_called_once_with(13, b"old")


def test_changed_selection(desktop):
    cb, send = desktop
    cb.GetClipboardSequenceNumber.side_effect = [1, 2, 2, 2, 2]
    cb.GetClipboardData.return_value = "outro"
    with pytest.raises(RuntimeError, match="seleção mudou"):
        w.insert(T, "Teste", "original")
    assert send.call_count == 1


def test_changed_focus(desktop):
    with pytest.raises(RuntimeError, match="janela mudou"):
        w.insert(w.Target(T.window, 4), "teste")
    desktop[1].assert_not_called()


def test_short(desktop):
    w.insert(T, "Coração 🐼")
    desktop[1].assert_called_once_with(w.keyboard.InputRequest("type", "Coração 🐼"), T.window)


def test_paste(desktop):
    cb, send = desktop
    w.insert(T, "Olá\nMundo")
    cb.SetClipboardText.assert_called_once_with("Olá\r\nMundo", 13)
    send.assert_called_once_with(w.keyboard.InputRequest("shortcut", "Ctrl+V"), T.window)
    cb.SetClipboardData.assert_called_with(13, b"old")


def test_sequence_change_does_not_cancel(desktop):
    cb, send = desktop
    cb.GetClipboardSequenceNumber.side_effect = [2, 3, 4, 5]
    w.insert(T, "Olá\nMundo")
    send.assert_called_once_with(w.keyboard.InputRequest("shortcut", "Ctrl+V"), T.window)
    cb.SetClipboardData.assert_called_with(13, b"old")


def test_concurrent_copy_before_paste(desktop, monkeypatch):
    cb, send = desktop
    monkeypatch.setattr(w, "_snapshot", Mock(side_effect=[{13: b"old"}, {13: b"new"}]))
    cb.GetClipboardData.side_effect = ["new", "new", "Olá\r\nMundo", "Olá\r\nMundo"]
    w.insert(T, "Olá\nMundo")
    assert cb.SetClipboardText.call_count == 2
    send.assert_called_once()
    cb.SetClipboardData.assert_called_with(13, b"new")


def test_concurrent_copy_after_paste(desktop):
    cb, send = desktop
    cb.GetClipboardData.side_effect = ["Olá\r\nMundo", "new"]
    w.insert(T, "Olá\nMundo")
    send.assert_called_once()
    cb.EmptyClipboard.assert_called_once()


def test_never_paste_unrelated_content(desktop):
    cb, send = desktop
    cb.GetClipboardData.return_value = "Outro texto"
    with pytest.raises(RuntimeError):
        w.insert(T, "Olá\nMundo")
    send.assert_not_called()


def test_no_copy(desktop):
    with pytest.raises(RuntimeError):
        w.read_selection(T)
    desktop[0].GetClipboardData.assert_not_called()


def test_flutter_pastes_even_short_text(desktop, monkeypatch):
    cb, send = desktop
    field = w.Target(T.window, T.focus, flutter=True)
    monkeypatch.setattr(w, "target", lambda: field)
    cb.GetClipboardData.return_value = "Olá"
    w.insert(field, "Olá")
    send.assert_called_once_with(w.keyboard.InputRequest("shortcut", "Ctrl+V"), T.window)
    w.time.sleep.assert_called_with(1.0)


def test_flutter_delayed_selection(desktop, monkeypatch):
    cb, send = desktop
    field = w.Target(T.window, T.focus, flutter=True)
    monkeypatch.setattr(w, "target", lambda: field)
    cb.GetClipboardSequenceNumber.side_effect = [1] * 70 + [2] * 4
    assert w.read_selection(field) == "Olá\r\nMundo"
    send.assert_called_once()
    cb.SetClipboardData.assert_called_once_with(13, b"old")


def test_wrong_owner_never_read_or_restore(desktop):
    cb, _ = desktop
    cb.GetClipboardSequenceNumber.side_effect = [1, 2]
    cb.GetClipboardOwner.return_value = None
    with pytest.raises(RuntimeError, match="origem"):
        w.read_selection(T)
    cb.GetClipboardData.assert_not_called()
    cb.EmptyClipboard.assert_not_called()


@pytest.mark.parametrize("actual", ["🐼fim", "🐼outra", "🐼oi"])
def test_native_replacement(desktop, monkeypatch, actual):
    cb, send = desktop
    field = w.Target(T.window, T.focus, native_edit=True)
    monkeypatch.setattr(w, "target", lambda: field)
    before = ("🐼oi".encode("utf-16-le"), 4, 8)
    after = (actual.encode("utf-16-le"), 4, 8)
    monkeypatch.setattr(w, "_edit_state", Mock(side_effect=[before, before] + [after] * 8))
    assert w.read_selection(field) == "oi"
    if actual == "🐼oi":
        with pytest.raises(RuntimeError, match="não mudou"):
            w.insert(field, "fim", "oi")
    else:
        assert w.insert(field, "fim", "oi") is (True if actual == "🐼fim" else None)
    cb.OpenClipboard.assert_not_called()
    send.assert_called_once()
