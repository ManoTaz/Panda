"""Testes unitários da Etapa 2.5 — Percepção estruturada avançada."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from panda.services.perception import CaptureFrame, HybridPerceptionService
from panda.services.ui_automation import (
    UIA_BUTTON_CONTROL_TYPE_ID,
    UIA_EDIT_CONTROL_TYPE_ID,
    UIA_EXPAND_COLLAPSE_PATTERN_ID,
    UIA_INVOKE_PATTERN_ID,
    UIA_PANE_CONTROL_TYPE_ID,
    UIA_SELECTION_ITEM_PATTERN_ID,
    UIA_TOGGLE_PATTERN_ID,
    UIA_VALUE_PATTERN_ID,
    UIElementNode,
    UIWindowElementsResult,
    UIWindowSnapshot,
    inspect_window_elements,
)
from panda.services.ui_session import UISessionRegistry
from panda.vision_ocr import OCRBox, OCRLayout, OCRLine, extract_layout, locate_text


@dataclass
class _FakeRect:
    left: int
    top: int
    right: int
    bottom: int


class _FakeValuePattern:
    def __init__(self, value: str, *, read_only: bool = False) -> None:
        self.CurrentValue = value
        self.CurrentIsReadOnly = read_only


class _FakeTogglePattern:
    def __init__(self, state: int) -> None:
        self.CurrentToggleState = state


class _FakeSelectionItemPattern:
    def __init__(self, selected: bool) -> None:
        self.CurrentIsSelected = selected


class _FakeExpandPattern:
    def __init__(self, state: int) -> None:
        self.CurrentExpandCollapseState = state


@dataclass
class _FakeNode:
    CurrentName: str = ""
    CurrentControlType: int = UIA_EDIT_CONTROL_TYPE_ID
    CurrentAutomationId: str = ""
    CurrentClassName: str = ""
    CurrentIsEnabled: bool = True
    CurrentIsPassword: bool = False
    CurrentHasKeyboardFocus: bool = False
    CurrentIsOffscreen: bool = False
    CurrentIsDialog: bool = False
    CurrentBoundingRectangle: _FakeRect | None = None
    patterns: dict[int, Any] = field(default_factory=dict)
    children: list[_FakeNode] = field(default_factory=list)

    def GetCurrentPattern(self, pattern_id: int) -> Any:
        if pattern_id in self.patterns:
            return self.patterns[pattern_id]
        raise RuntimeError(f"Pattern {pattern_id} não suportado")


class _FakeWalker:
    def __init__(self, parent_map: dict[int, list[_FakeNode]]) -> None:
        self._children = parent_map

    def GetFirstChildElement(self, el: _FakeNode) -> _FakeNode | None:
        kids = self._children.get(id(el), [])
        return kids[0] if kids else None

    def GetNextSiblingElement(self, el: _FakeNode) -> _FakeNode | None:
        for kids in self._children.values():
            for idx, item in enumerate(kids):
                if item is el:
                    return kids[idx + 1] if idx + 1 < len(kids) else None
        return None


class _FakeAutomation:
    def __init__(self, root: _FakeNode, focused: _FakeNode | None) -> None:
        self._root = root
        self._focused = focused
        mapping: dict[int, list[_FakeNode]] = {}
        self._index(root, mapping)
        self.ControlViewWalker = _FakeWalker(mapping)

    def _index(self, el: _FakeNode, mapping: dict[int, list[_FakeNode]]) -> None:
        mapping[id(el)] = list(el.children)
        for child in el.children:
            self._index(child, mapping)

    def ElementFromHandle(self, hwnd: int) -> _FakeNode:
        return self._root

    def GetFocusedElement(self) -> _FakeNode | None:
        return self._focused


class _FakeImage:
    size = (800, 600)


def test_inspect_window_elements_collects_roles_actions_states_and_blocks_password():
    width_field = _FakeNode(
        CurrentName="Largura",
        CurrentControlType=UIA_EDIT_CONTROL_TYPE_ID,
        CurrentAutomationId="txt_width",
        CurrentHasKeyboardFocus=True,
        CurrentBoundingRectangle=_FakeRect(10, 20, 110, 50),
        patterns={UIA_VALUE_PATTERN_ID: _FakeValuePattern("1080")},
    )
    password_field = _FakeNode(
        CurrentName="Senha",
        CurrentControlType=UIA_EDIT_CONTROL_TYPE_ID,
        CurrentIsPassword=True,
        patterns={UIA_VALUE_PATTERN_ID: _FakeValuePattern("segredo-123")},
    )
    create_btn = _FakeNode(
        CurrentName="Criar",
        CurrentControlType=UIA_BUTTON_CONTROL_TYPE_ID,
        CurrentBoundingRectangle=_FakeRect(200, 300, 300, 340),
        patterns={UIA_INVOKE_PATTERN_ID: object()},
    )
    transparent_cb = _FakeNode(
        CurrentName="Fundo transparente",
        CurrentControlType=50002,
        patterns={UIA_TOGGLE_PATTERN_ID: _FakeTogglePattern(1)},
    )
    tab_item = _FakeNode(
        CurrentName="Avançado",
        CurrentControlType=50019,
        patterns={
            UIA_SELECTION_ITEM_PATTERN_ID: _FakeSelectionItemPattern(True),
            UIA_EXPAND_COLLAPSE_PATTERN_ID: _FakeExpandPattern(1),
        },
    )
    offscreen_btn = _FakeNode(
        CurrentName="Oculto",
        CurrentControlType=UIA_BUTTON_CONTROL_TYPE_ID,
        CurrentIsOffscreen=True,
        patterns={UIA_INVOKE_PATTERN_ID: object()},
    )
    root = _FakeNode(
        CurrentName="Novo documento",
        CurrentControlType=50032,
        children=[width_field, password_field, create_btn, transparent_cb, tab_item, offscreen_btn],
    )

    result = inspect_window_elements(
        automation_factory=lambda: (_FakeAutomation(root, width_field), None),
        window_info_provider=lambda _: (4040, "Novo documento", "editor.exe"),
    )

    assert result.snapshot.coverage == "full"
    assert len(result.elements) == 5  # offscreen ignorado por padrão
    by_name = {el.name: el for el in result.elements}
    assert by_name["Largura"].role == "textbox"
    assert by_name["Largura"].value == "1080"
    assert "set_value" in by_name["Largura"].supported_actions
    assert by_name["Largura"].rect is not None and by_name["Largura"].rect.width == 100

    assert by_name["Senha"].is_password is True
    assert by_name["Senha"].value is None
    assert "set_value" not in by_name["Senha"].supported_actions

    assert by_name["Criar"].role == "button"
    assert "invoke" in by_name["Criar"].supported_actions

    assert by_name["Fundo transparente"].role == "checkbox"
    assert by_name["Fundo transparente"].states["checked"] is True
    assert "toggle" in by_name["Fundo transparente"].supported_actions

    assert by_name["Avançado"].states["selected"] is True
    assert by_name["Avançado"].states["expanded"] is True


def test_ui_session_registry_hides_hwnd_enforces_scope_and_invalidates():
    now = [100.0]
    reg = UISessionRegistry(ttl_s=10.0, clock=lambda: now[0])

    snap = UIWindowSnapshot(hwnd=98765, title="Editor", process_name="editor.exe", coverage="full")
    nodes = [
        UIElementNode(
            name="Criar",
            role="button",
            control_type="Button",
            supported_actions=("invoke",),
        )
    ]

    with pytest.raises(PermissionError):
        reg.store(snap, nodes, allowed_processes={"notepad.exe"})

    stored = reg.store(snap, nodes, raw_elements=["raw-com"], allowed_processes={"editor.exe"})
    compact = stored.to_model_dict()
    assert compact["window"]["id"] == "window_01"
    assert "hwnd" not in compact["window"]
    assert compact["elements"][0]["id"] == "element_01"
    assert compact["elements"][0]["role"] == "button"

    resolved = reg.resolve("element_01", window_id="window_01", current_hwnd=98765)
    assert resolved is not None and resolved.raw_element == "raw-com"

    # Mudança de foco invalida imediatamente a sessão anterior.
    assert reg.resolve("element_01", current_hwnd=11111) is None
    assert reg.active_snapshot is None

    # Expiração por TTL também invalida.
    reg.store(snap, nodes)
    now[0] += 11.0
    assert reg.resolve("element_01") is None


def test_spatial_ocr_supports_negative_coords_dpi_and_locate_text():
    payload = {
        "lines": [
            {
                "text": "Salvar como",
                "words": [
                    {"text": "Salvar", "x": 100, "y": 50, "width": 60, "height": 20},
                    {"text": "como", "x": 168, "y": 50, "width": 44, "height": 20},
                ],
            },
            {
                "text": "Exportar PNG",
                "words": [
                    {"text": "Exportar", "x": 300, "y": 200, "width": 80, "height": 24},
                    {"text": "PNG", "x": 388, "y": 200, "width": 36, "height": 24},
                ],
            },
        ]
    }
    layout = extract_layout(
        _FakeImage(),
        origin_x=-1920,
        origin_y=0,
        dpi_scale=1.25,
        layout_provider=lambda _img: payload,
    )
    assert layout.readable is True
    assert len(layout.lines) == 2

    matches = locate_text(layout, "exportar")
    assert len(matches) == 1
    export_line = matches[0]
    assert export_line.x == 300
    assert export_line.width == 124
    sx, sy, sw, sh = export_line.screen_rect(
        origin_x=layout.origin_x,
        origin_y=layout.origin_y,
        dpi_scale=layout.dpi_scale,
    )
    assert sx == -1920 + round(300 / 1.25)
    assert sy == round(200 / 1.25)
    assert sw == round(124 / 1.25)
    assert sh == round(24 / 1.25)


def test_hybrid_perception_prioritizes_uia_then_ocr_then_vision():
    ocr_calls = 0
    vision_calls = 0
    uia_calls = 0

    def _uia_full(_hwnd):
        nonlocal uia_calls
        uia_calls += 1
        return UIWindowElementsResult(
            snapshot=UIWindowSnapshot(hwnd=10, title="Notas", process_name="notepad.exe", coverage="full"),
            elements=[UIElementNode(name="Editor", role="textbox", supported_actions=("set_value",))],
        )

    def _ocr(_img, **_kw):
        nonlocal ocr_calls
        ocr_calls += 1
        line = OCRLine("Exportar", 20, 40, 80, 20, (OCRBox("Exportar", 20, 40, 80, 20),))
        return OCRLayout(lines=(line,), text="Exportar", readable=True)

    def _vision(_img, _goal):
        nonlocal vision_calls
        vision_calls += 1
        return "Ícone de exportação no canto superior direito."

    svc = HybridPerceptionService(
        uia_inspector=_uia_full,
        ocr_extractor=_ocr,
        capture_provider=lambda _hwnd: CaptureFrame(image=_FakeImage(), origin_x=0, origin_y=0, dpi_scale=1.0),
        vision_analyzer=_vision,
        cache_ttl_s=5.0,
    )

    # 1. UIA suficiente: nunca aciona OCR nem visão.
    res1 = svc.observe(10, allow_ocr=True, allow_vision=True)
    assert res1.level == "uia"
    assert res1.metrics.cache_hit is False
    assert ocr_calls == 0
    assert vision_calls == 0

    # 2. Cache hit dentro do TTL.
    res2 = svc.observe(10, allow_ocr=True, allow_vision=True)
    assert res2.metrics.cache_hit is True
    assert uia_calls == 1

    # 3. UIA limitada (Flutter/Ruby): cai para OCR espacial sem chamar visão.
    def _uia_limited(_hwnd):
        return UIWindowElementsResult(
            snapshot=UIWindowSnapshot(hwnd=20, title="Ruby", process_name="ruby.exe", coverage="limited"),
            elements=[],
        )

    svc2 = HybridPerceptionService(
        uia_inspector=_uia_limited,
        ocr_extractor=_ocr,
        capture_provider=lambda _hwnd: CaptureFrame(image=_FakeImage()),
        vision_analyzer=_vision,
    )
    res_ocr = svc2.observe(20, allow_ocr=True, allow_vision=True)
    assert res_ocr.level == "ocr"
    assert ocr_calls == 1
    assert vision_calls == 0
    assert res_ocr.requires_disambiguation is False

    # 4. UIA limitada + OCR ilegível: cai para visão multimodal com flag de ambiguidade.
    def _ocr_empty(_img, **_kw):
        return OCRLayout(lines=(), text="", readable=False)

    svc3 = HybridPerceptionService(
        uia_inspector=_uia_limited,
        ocr_extractor=_ocr_empty,
        capture_provider=lambda _hwnd: CaptureFrame(image=_FakeImage()),
        vision_analyzer=_vision,
    )
    res_vis = svc3.observe(20, goal="encontrar ícone exportar", allow_ocr=True, allow_vision=True)
    assert res_vis.level == "vision"
    assert vision_calls == 1
    assert res_vis.requires_disambiguation is True
    assert "exportação" in (res_vis.vision_summary or "")
