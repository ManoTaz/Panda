"""Testes unitários da camada somente leitura de UI Automation (Fase 2.1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from panda.services.ui_automation import (
    MAX_VALUE_PREVIEW_CHARS,
    MAX_VISIBLE_BUTTONS,
    UIA_BUTTON_CONTROL_TYPE_ID,
    UIA_EDIT_CONTROL_TYPE_ID,
    UIA_PANE_CONTROL_TYPE_ID,
    UIA_TEXT_PATTERN_ID,
    UIA_VALUE_PATTERN_ID,
    inspect_active_window,
)


class _FakeRange:
    def __init__(self, text: str) -> None:
        self._text = text

    def GetText(self, max_length: int) -> str:
        return self._text[:max_length]


class _FakeSelection:
    def __init__(self, ranges: list[_FakeRange]) -> None:
        self._ranges = ranges

    @property
    def Length(self) -> int:
        return len(self._ranges)

    def GetElement(self, idx: int) -> _FakeRange:
        return self._ranges[idx]


class _FakeTextPattern:
    def __init__(self, doc_text: str, selection: str = "") -> None:
        self.DocumentRange = _FakeRange(doc_text)
        self._selection = _FakeSelection([_FakeRange(selection)] if selection else [])

    def GetSelection(self) -> _FakeSelection:
        return self._selection


class _FakeValuePattern:
    def __init__(self, value: str, *, read_only: bool = False) -> None:
        self.CurrentValue = value
        self.CurrentIsReadOnly = read_only


@dataclass
class _FakeElement:
    CurrentName: str = ""
    CurrentControlType: int = UIA_EDIT_CONTROL_TYPE_ID
    CurrentAutomationId: str = ""
    CurrentClassName: str = ""
    CurrentIsEnabled: bool = True
    CurrentIsPassword: bool = False
    CurrentHasKeyboardFocus: bool = True
    CurrentIsDialog: bool = False
    patterns: dict[int, Any] = field(default_factory=dict)
    children: list[_FakeElement] = field(default_factory=list)

    def GetCurrentPattern(self, pattern_id: int) -> Any:
        if pattern_id in self.patterns:
            return self.patterns[pattern_id]
        raise RuntimeError(f"Pattern {pattern_id} não suportado")


class _FakeWalker:
    def __init__(self, parent_map: dict[int, list[_FakeElement]]) -> None:
        self._children = parent_map

    def GetFirstChildElement(self, el: _FakeElement) -> _FakeElement | None:
        kids = self._children.get(id(el), [])
        return kids[0] if kids else None

    def GetNextSiblingElement(self, el: _FakeElement) -> _FakeElement | None:
        for kids in self._children.values():
            for idx, item in enumerate(kids):
                if item is el:
                    return kids[idx + 1] if idx + 1 < len(kids) else None
        return None


class _FakeAutomation:
    def __init__(self, root: _FakeElement | None, focused: _FakeElement | None) -> None:
        self._root = root
        self._focused = focused
        mapping: dict[int, list[_FakeElement]] = {}
        if root is not None:
            self._index(root, mapping)
        self.ControlViewWalker = _FakeWalker(mapping)

    def _index(self, el: _FakeElement, mapping: dict[int, list[_FakeElement]]) -> None:
        mapping[id(el)] = list(el.children)
        for child in el.children:
            self._index(child, mapping)

    def ElementFromHandle(self, hwnd: int) -> _FakeElement | None:
        return self._root

    def GetFocusedElement(self) -> _FakeElement | None:
        return self._focused


def test_value_and_text_patterns_full_coverage_and_truncation():
    long_text = "A" * (MAX_VALUE_PREVIEW_CHARS + 500)
    focused = _FakeElement(
        CurrentName="Editor",
        CurrentControlType=UIA_EDIT_CONTROL_TYPE_ID,
        CurrentAutomationId="editor_1",
        CurrentClassName="Edit",
        patterns={
            UIA_TEXT_PATTERN_ID: _FakeTextPattern(long_text, selection="trecho selecionado"),
            UIA_VALUE_PATTERN_ID: _FakeValuePattern("valor fallback"),
        },
    )
    root = _FakeElement(CurrentName="Bloco de Notas", CurrentControlType=50032, children=[focused])

    snap = inspect_active_window(
        automation_factory=lambda: (_FakeAutomation(root, focused), None),
        window_info_provider=lambda _: (1234, "Sem título - Bloco de Notas", "notepad.exe"),
    )
    assert snap.hwnd == 1234
    assert snap.process_name == "notepad.exe"
    assert snap.coverage == "full"
    assert snap.focused_element is not None
    assert snap.focused_element.is_editable is True
    assert snap.focused_element.is_password is False
    assert snap.focused_element.selected_text == "trecho selecionado"
    assert snap.focused_element.value_preview is not None
    assert len(snap.focused_element.value_preview) == MAX_VALUE_PREVIEW_CHARS


def test_value_pattern_only_returns_full_coverage():
    focused = _FakeElement(
        CurrentName="Campo",
        CurrentControlType=UIA_EDIT_CONTROL_TYPE_ID,
        patterns={UIA_VALUE_PATTERN_ID: _FakeValuePattern("Olá Panda")},
    )
    snap = inspect_active_window(
        automation_factory=lambda: (_FakeAutomation(focused, focused), None),
        window_info_provider=lambda _: (42, "Editor", "editor.exe"),
    )
    assert snap.coverage == "full"
    assert snap.focused_element is not None
    assert snap.focused_element.value_preview == "Olá Panda"
    assert snap.focused_element.selected_text is None


def test_password_field_strictly_blocks_value_and_selection():
    focused = _FakeElement(
        CurrentName="Senha",
        CurrentControlType=UIA_EDIT_CONTROL_TYPE_ID,
        CurrentIsPassword=True,
        patterns={
            UIA_TEXT_PATTERN_ID: _FakeTextPattern("segredo-super-secreto", selection="segredo"),
            UIA_VALUE_PATTERN_ID: _FakeValuePattern("segredo-super-secreto"),
        },
    )
    snap = inspect_active_window(
        automation_factory=lambda: (_FakeAutomation(focused, focused), None),
        window_info_provider=lambda _: (99, "Login", "app.exe"),
    )
    assert snap.focused_element is not None
    assert snap.focused_element.is_password is True
    assert snap.focused_element.value_preview is None
    assert snap.focused_element.selected_text is None
    assert snap.coverage == "partial"


def test_flutter_or_custom_app_without_text_returns_limited_or_partial():
    # Apenas contêiner genérico (típico Flutter/Ruby)
    pane = _FakeElement(
        CurrentName="Ruby",
        CurrentControlType=UIA_PANE_CONTROL_TYPE_ID,
        CurrentClassName="FLUTTER_RUNNER_WIN32_WINDOW",
    )
    snap = inspect_active_window(
        automation_factory=lambda: (_FakeAutomation(pane, pane), None),
        window_info_provider=lambda _: (777, "Ruby", "ruby.exe"),
    )
    assert snap.coverage == "limited"
    assert snap.focused_element is not None
    assert snap.focused_element.value_preview is None
    assert snap.focused_element.selected_text is None

    # Controle identificado, mas sem texto exposto -> partial
    widget = _FakeElement(
        CurrentName="CanvasEditor",
        CurrentControlType=UIA_EDIT_CONTROL_TYPE_ID,
        CurrentAutomationId="canvas_main",
    )
    snap2 = inspect_active_window(
        automation_factory=lambda: (_FakeAutomation(pane, widget), None),
        window_info_provider=lambda _: (777, "Ruby", "ruby.exe"),
    )
    assert snap2.coverage == "partial"


def test_com_error_or_unavailable_returns_coverage_none():
    def _broken_factory():
        raise OSError("COM indisponível")

    snap = inspect_active_window(
        automation_factory=_broken_factory,
        window_info_provider=lambda _: (10, "Janela", "app.exe"),
    )
    assert snap.coverage == "none"
    assert snap.notes is not None and "COM indisponível" in snap.notes


def test_button_limit_and_modal_dialog_detection():
    buttons = [
        _FakeElement(CurrentName=f"Botão {i}", CurrentControlType=UIA_BUTTON_CONTROL_TYPE_ID)
        for i in range(30)
    ]
    dialog = _FakeElement(CurrentName="Confirmar", CurrentControlType=50032, CurrentIsDialog=True)
    root = _FakeElement(
        CurrentName="App",
        CurrentControlType=50032,
        children=buttons + [dialog],
    )
    snap = inspect_active_window(
        automation_factory=lambda: (_FakeAutomation(root, None), None),
        window_info_provider=lambda _: (555, "App", "app.exe"),
    )
    assert len(snap.visible_buttons) == MAX_VISIBLE_BUTTONS
    assert snap.has_modal_dialog is True
