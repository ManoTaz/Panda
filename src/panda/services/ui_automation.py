"""Camada de observação estruturada e somente leitura via Windows UI Automation (UIA).

Este módulo nunca executa cliques, digitação, alteração de foco ou padrões de escrita
(`SetValue`, `Invoke`). Campos de senha (`IsPassword=True`) têm `value_preview` e
`selected_text` estritamente bloqueados (`None`).
"""

from __future__ import annotations

import ctypes
import logging
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Literal

import psutil

logger = logging.getLogger("panda.services.ui_automation")

CoverageLevel = Literal["full", "partial", "limited", "none"]

# UIA ControlType IDs
UIA_BUTTON_CONTROL_TYPE_ID = 50000
UIA_COMBOBOX_CONTROL_TYPE_ID = 50003
UIA_EDIT_CONTROL_TYPE_ID = 50004
UIA_GROUP_CONTROL_TYPE_ID = 50026
UIA_DOCUMENT_CONTROL_TYPE_ID = 50030
UIA_WINDOW_CONTROL_TYPE_ID = 50032
UIA_PANE_CONTROL_TYPE_ID = 50033

# UIA Pattern IDs
UIA_INVOKE_PATTERN_ID = 10000
UIA_SELECTION_PATTERN_ID = 10001
UIA_VALUE_PATTERN_ID = 10002
UIA_SCROLL_PATTERN_ID = 10004
UIA_EXPAND_COLLAPSE_PATTERN_ID = 10005
UIA_SELECTION_ITEM_PATTERN_ID = 10010
UIA_TEXT_PATTERN_ID = 10014
UIA_TOGGLE_PATTERN_ID = 10015

MAX_VALUE_PREVIEW_CHARS = 4000
MAX_STRUCTURED_VALUE_CHARS = 500
MAX_VISIBLE_BUTTONS = 15
MAX_STRUCTURED_ELEMENTS = 80
MAX_NODES = 150
MAX_DEPTH = 4

_CONTROL_TYPE_NAMES: dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
}

_EDITABLE_CONTROL_TYPES = frozenset({"Edit", "Document", "ComboBox"})
_GENERIC_CONTAINER_TYPES = frozenset({"Window", "Pane", "Custom", "Group", ""})

_ROLE_MAP: dict[str, str] = {
    "Button": "button",
    "SplitButton": "button",
    "CheckBox": "checkbox",
    "ComboBox": "combobox",
    "Edit": "textbox",
    "Document": "textbox",
    "Hyperlink": "link",
    "List": "list",
    "ListItem": "listitem",
    "Menu": "menu",
    "MenuBar": "menubar",
    "MenuItem": "menuitem",
    "RadioButton": "radiobutton",
    "Slider": "slider",
    "Spinner": "spinner",
    "Tab": "tab",
    "TabItem": "tabitem",
    "Table": "table",
    "DataGrid": "table",
    "DataItem": "row",
    "Text": "text",
    "ToolBar": "toolbar",
    "Tree": "tree",
    "TreeItem": "treeitem",
    "Window": "window",
    "Pane": "pane",
    "Group": "group",
    "Custom": "custom",
}

_ACTIONABLE_CONTROL_TYPES = frozenset(
    {
        "Button",
        "SplitButton",
        "CheckBox",
        "ComboBox",
        "Edit",
        "Document",
        "Hyperlink",
        "ListItem",
        "MenuItem",
        "RadioButton",
        "Slider",
        "Spinner",
        "TabItem",
        "TreeItem",
        "DataItem",
    }
)

_UIA_CLIENT_MODULE: Any = None
_UIA_MODULE_ATTEMPTED = False


@dataclass(frozen=True)
class UIElementSnapshot:
    """Instantâneo somente leitura de um controle focado via UI Automation."""

    name: str = ""
    control_type: str = ""
    automation_id: str = ""
    class_name: str = ""
    is_enabled: bool = True
    is_password: bool = False
    is_editable: bool = False
    value_preview: str | None = None
    selected_text: str | None = None
    has_focus: bool = False


@dataclass(frozen=True)
class UIElementRect:
    """Retângulo delimitador em coordenadas físicas da tela."""

    x: int
    y: int
    width: int
    height: int

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass(frozen=True)
class UIElementNode:
    """Representação compacta e segura de um elemento UIA para percepção estruturada."""

    name: str = ""
    role: str = "element"
    control_type: str = ""
    automation_id: str = ""
    class_name: str = ""
    enabled: bool = True
    is_password: bool = False
    is_editable: bool = False
    has_focus: bool = False
    is_offscreen: bool = False
    value: str | None = None
    selected_text: str | None = None
    rect: UIElementRect | None = None
    supported_actions: tuple[str, ...] = ()
    states: dict[str, Any] = field(default_factory=dict)

    def to_compact_dict(self, element_id: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": element_id,
            "role": self.role,
            "name": self.name,
            "enabled": self.enabled,
        }
        if self.value is not None and not self.is_password:
            payload["value"] = self.value
        if self.is_password:
            payload["is_password"] = True
        if self.has_focus:
            payload["has_focus"] = True
        if self.supported_actions:
            payload["supported_actions"] = list(self.supported_actions)
        if self.states:
            payload["states"] = dict(self.states)
        if self.rect is not None:
            payload["rect"] = self.rect.to_dict()
        return payload


@dataclass(frozen=True)
class UIWindowSnapshot:
    """Instantâneo somente leitura da janela ativa via UI Automation."""

    hwnd: int = 0
    title: str = ""
    process_name: str = ""
    focused_element: UIElementSnapshot | None = None
    has_modal_dialog: bool = False
    visible_buttons: list[str] = field(default_factory=list)
    coverage: CoverageLevel = "none"
    notes: str | None = None


@dataclass
class UIWindowElementsResult:
    """Resultado estendido da observação UIA com lista compacta de elementos."""

    snapshot: UIWindowSnapshot
    elements: list[UIElementNode] = field(default_factory=list)
    raw_elements: list[Any] = field(default_factory=list)


def _truncate_text(text: str | None, limit: int = MAX_VALUE_PREVIEW_CHARS) -> str | None:
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return text[:limit]


def _safe_attr(obj: Any, attr: str, default: Any = None) -> Any:
    try:
        val = getattr(obj, attr, default)
        return default if val is None else val
    except Exception:
        return default


def _control_type_label(raw_type: Any) -> str:
    if isinstance(raw_type, str):
        return raw_type
    if isinstance(raw_type, int):
        return _CONTROL_TYPE_NAMES.get(raw_type, f"ControlType({raw_type})")
    return ""


def _read_text_patterns(
    element: Any,
    *,
    uia_mod: Any = None,
    max_chars: int = MAX_VALUE_PREVIEW_CHARS,
) -> tuple[str | None, str | None, bool]:
    """Lê `(value_preview, selected_text, is_editable_hint)` via TextPattern e ValuePattern."""
    value_preview: str | None = None
    selected_text: str | None = None
    has_value_pattern = False

    get_pattern = getattr(element, "GetCurrentPattern", None)
    if not callable(get_pattern):
        return None, None, False

    # 1. TextPattern (seleção ativa e texto visível)
    try:
        raw_text_pat = get_pattern(UIA_TEXT_PATTERN_ID)
        if raw_text_pat is not None:
            text_pat = raw_text_pat
            if uia_mod is not None and hasattr(raw_text_pat, "QueryInterface"):
                text_iface = getattr(uia_mod, "IUIAutomationTextPattern", None)
                if text_iface is not None:
                    text_pat = raw_text_pat.QueryInterface(text_iface)
            get_sel = getattr(text_pat, "GetSelection", None)
            if callable(get_sel):
                sel_ranges = get_sel()
                if sel_ranges is not None:
                    raw_len = getattr(sel_ranges, "Length", None)
                    sel_len = int((len(sel_ranges) if raw_len is None else raw_len) or 0)
                    if sel_len > 0:
                        first_range = (
                            sel_ranges.GetElement(0)
                            if hasattr(sel_ranges, "GetElement")
                            else sel_ranges[0]
                        )
                        get_text = getattr(first_range, "GetText", None)
                        if callable(get_text):
                            sel_str = get_text(max_chars)
                            if isinstance(sel_str, str):
                                selected_text = _truncate_text(sel_str, max_chars)
            doc_range = getattr(text_pat, "DocumentRange", None)
            if doc_range is not None:
                get_text = getattr(doc_range, "GetText", None)
                if callable(get_text):
                    doc_str = get_text(max_chars)
                    if isinstance(doc_str, str):
                        value_preview = _truncate_text(doc_str, max_chars)
    except Exception:
        pass

    # 2. ValuePattern (campos Edit / Document / ComboBox)
    try:
        raw_val_pat = get_pattern(UIA_VALUE_PATTERN_ID)
        if raw_val_pat is not None:
            val_pat = raw_val_pat
            if uia_mod is not None and hasattr(raw_val_pat, "QueryInterface"):
                val_iface = getattr(uia_mod, "IUIAutomationValuePattern", None)
                if val_iface is not None:
                    val_pat = raw_val_pat.QueryInterface(val_iface)
            is_ro = bool(_safe_attr(val_pat, "CurrentIsReadOnly", False))
            has_value_pattern = not is_ro
            if value_preview is None:
                cur_val = _safe_attr(val_pat, "CurrentValue", None)
                if isinstance(cur_val, str):
                    value_preview = _truncate_text(cur_val, max_chars)
    except Exception:
        pass

    return value_preview, selected_text, has_value_pattern


def _snapshot_element(
    element: Any,
    *,
    uia_mod: Any = None,
    has_focus: bool = False,
) -> UIElementSnapshot:
    name = str(_safe_attr(element, "CurrentName", "") or "")
    raw_ct = _safe_attr(element, "CurrentControlType", "")
    control_type = _control_type_label(raw_ct)
    automation_id = str(_safe_attr(element, "CurrentAutomationId", "") or "")
    class_name = str(_safe_attr(element, "CurrentClassName", "") or "")
    is_enabled = bool(_safe_attr(element, "CurrentIsEnabled", True))
    is_password = bool(_safe_attr(element, "CurrentIsPassword", False))
    focus_state = bool(_safe_attr(element, "CurrentHasKeyboardFocus", has_focus))

    value_preview: str | None = None
    selected_text: str | None = None
    has_writable_value = False

    # Segurança estrita: nunca ler conteúdo ou seleção de campos de senha.
    if not is_password:
        value_preview, selected_text, has_writable_value = _read_text_patterns(
            element,
            uia_mod=uia_mod,
        )

    is_editable = (not is_password) and (
        control_type in _EDITABLE_CONTROL_TYPES or has_writable_value
    )
    if is_password and control_type in _EDITABLE_CONTROL_TYPES:
        is_editable = True

    return UIElementSnapshot(
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        class_name=class_name,
        is_enabled=is_enabled,
        is_password=is_password,
        is_editable=is_editable,
        value_preview=value_preview,
        selected_text=selected_text,
        has_focus=focus_state,
    )


def _blocks_window(root, node, depth: int, control_type: str) -> bool:
    if _safe_attr(node, "CurrentIsDialog", False):
        return True
    if control_type != "Window":
        return False
    # UWP expõe a barra de título e o conteúdo como janelas irmãs do host.
    if depth == 1 and _safe_attr(root, "CurrentClassName", "") == "ApplicationFrameWindow":
        cls = _safe_attr(node, "CurrentClassName", "")
        if cls in {"ApplicationFrameTitleBarWindow", "Windows.UI.Core.CoreWindow"}:
            pattern = _try_get_pattern(node, 10009, _UIA_CLIENT_MODULE, "IUIAutomationWindowPattern")
            return bool(_safe_attr(pattern, "CurrentIsModal", False))
    return True


def _walk_buttons_and_dialogs(
    automation: Any,
    root: Any,
    *,
    max_nodes: int = MAX_NODES,
    max_depth: int = MAX_DEPTH,
    max_buttons: int = MAX_VISIBLE_BUTTONS,
) -> tuple[list[str], bool]:
    """Percorre BFS limitado na árvore de controles para listar botões e diálogos modais."""
    buttons: list[str] = []
    seen_buttons: set[str] = set()
    has_modal_dialog = False

    walker = _safe_attr(automation, "ControlViewWalker", None)
    if walker is None or root is None:
        return buttons, False

    get_first = getattr(walker, "GetFirstChildElement", None)
    get_next = getattr(walker, "GetNextSiblingElement", None)
    if not callable(get_first) or not callable(get_next):
        return buttons, False

    queue: list[tuple[Any, int]] = [(root, 0)]
    visited = 0

    while queue and visited < max_nodes:
        node, depth = queue.pop(0)
        visited += 1

        raw_ct = _safe_attr(node, "CurrentControlType", "")
        ct_label = _control_type_label(raw_ct)

        if depth > 0 and _blocks_window(root, node, depth, ct_label):
            has_modal_dialog = True

        if ct_label == "Button" and len(buttons) < max_buttons:
            btn_name = str(_safe_attr(node, "CurrentName", "") or "").strip()
            if btn_name and btn_name.casefold() not in seen_buttons:
                seen_buttons.add(btn_name.casefold())
                buttons.append(btn_name)

        if depth >= max_depth or visited >= max_nodes:
            continue

        try:
            child = get_first(node)
        except Exception:
            child = None

        while child is not None and (visited + len(queue)) < max_nodes:
            queue.append((child, depth + 1))
            try:
                child = get_next(child)
            except Exception:
                break

    return buttons, has_modal_dialog


def _read_bounding_rect(element: Any) -> UIElementRect | None:
    raw = _safe_attr(element, "CurrentBoundingRectangle", None)
    if raw is None:
        return None
    try:
        if hasattr(raw, "left") and hasattr(raw, "top"):
            left = int(raw.left)
            top = int(raw.top)
            right = int(raw.right)
            bottom = int(raw.bottom)
        elif isinstance(raw, (tuple, list)) and len(raw) >= 4:
            left, top, right, bottom = (int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3]))
        else:
            return None
        width = max(0, right - left)
        height = max(0, bottom - top)
        if width == 0 and height == 0:
            return None
        return UIElementRect(x=left, y=top, width=width, height=height)
    except Exception:
        return None


def _try_get_pattern(element: Any, pattern_id: int, uia_mod: Any = None, iface_name: str = "") -> Any:
    get_pattern = getattr(element, "GetCurrentPattern", None)
    if not callable(get_pattern):
        return None
    try:
        raw_pat = get_pattern(pattern_id)
        if raw_pat is None:
            return None
        if uia_mod is None and hasattr(raw_pat, "QueryInterface"):
            uia_mod = _load_uia_module()
            iface_name = {
                UIA_INVOKE_PATTERN_ID: "IUIAutomationInvokePattern",
                UIA_VALUE_PATTERN_ID: "IUIAutomationValuePattern",
                UIA_SELECTION_ITEM_PATTERN_ID: "IUIAutomationSelectionItemPattern",
                UIA_TOGGLE_PATTERN_ID: "IUIAutomationTogglePattern",
                UIA_SCROLL_PATTERN_ID: "IUIAutomationScrollPattern",
            }.get(pattern_id, "")
        if uia_mod is not None and iface_name and hasattr(raw_pat, "QueryInterface"):
            iface = getattr(uia_mod, iface_name, None)
            if iface is not None:
                return raw_pat.QueryInterface(iface)
        return raw_pat
    except Exception:
        return None


def _inspect_element_patterns_and_states(
    element: Any,
    *,
    uia_mod: Any = None,
    is_password: bool = False,
    max_value_chars: int = MAX_STRUCTURED_VALUE_CHARS,
) -> tuple[str | None, str | None, tuple[str, ...], dict[str, Any]]:
    """Consulta padrões suportados e estados sem executar nenhuma ação de escrita."""
    actions: list[str] = []
    states: dict[str, Any] = {}
    value_preview: str | None = None
    selected_text: str | None = None

    if not is_password:
        value_preview, selected_text, has_writable_value = _read_text_patterns(
            element,
            uia_mod=uia_mod,
            max_chars=max_value_chars,
        )
        if has_writable_value:
            actions.append("set_value")
        if value_preview is not None or selected_text is not None:
            actions.append("read_text")

    if _try_get_pattern(element, UIA_INVOKE_PATTERN_ID, uia_mod, "IUIAutomationInvokePattern") is not None:
        actions.append("invoke")

    toggle_pat = _try_get_pattern(element, UIA_TOGGLE_PATTERN_ID, uia_mod, "IUIAutomationTogglePattern")
    if toggle_pat is not None:
        actions.append("toggle")
        raw_state = _safe_attr(toggle_pat, "CurrentToggleState", None)
        if isinstance(raw_state, int):
            states["checked"] = {0: False, 1: True, 2: "indeterminate"}.get(raw_state, False)

    sel_item_pat = _try_get_pattern(
        element, UIA_SELECTION_ITEM_PATTERN_ID, uia_mod, "IUIAutomationSelectionItemPattern"
    )
    if sel_item_pat is not None:
        actions.append("select")
        is_sel = _safe_attr(sel_item_pat, "CurrentIsSelected", None)
        if is_sel is not None:
            states["selected"] = bool(is_sel)

    expand_pat = _try_get_pattern(
        element, UIA_EXPAND_COLLAPSE_PATTERN_ID, uia_mod, "IUIAutomationExpandCollapsePattern"
    )
    if expand_pat is not None:
        actions.append("expand_collapse")
        exp_state = _safe_attr(expand_pat, "CurrentExpandCollapseState", None)
        if isinstance(exp_state, int):
            states["expanded"] = exp_state in {1, 2}

    if _try_get_pattern(element, UIA_SCROLL_PATTERN_ID, uia_mod, "IUIAutomationScrollPattern") is not None:
        actions.append("scroll")

    if _try_get_pattern(element, UIA_SELECTION_PATTERN_ID, uia_mod, "IUIAutomationSelectionPattern") is not None:
        if "select" not in actions:
            actions.append("select")

    return value_preview, selected_text, tuple(dict.fromkeys(actions)), states


def _build_element_node(
    element: Any,
    *,
    uia_mod: Any = None,
    has_focus: bool = False,
    max_value_chars: int = MAX_STRUCTURED_VALUE_CHARS,
) -> UIElementNode:
    name = str(_safe_attr(element, "CurrentName", "") or "").strip()
    control_type = _control_type_label(_safe_attr(element, "CurrentControlType", ""))
    automation_id = str(_safe_attr(element, "CurrentAutomationId", "") or "").strip()
    class_name = str(_safe_attr(element, "CurrentClassName", "") or "").strip()
    enabled = bool(_safe_attr(element, "CurrentIsEnabled", True))
    is_password = bool(_safe_attr(element, "CurrentIsPassword", False))
    focus_state = bool(_safe_attr(element, "CurrentHasKeyboardFocus", has_focus))
    is_offscreen = bool(_safe_attr(element, "CurrentIsOffscreen", False))
    is_dialog = bool(_safe_attr(element, "CurrentIsDialog", False))

    role = "dialog" if is_dialog else _ROLE_MAP.get(control_type, control_type.casefold() or "element")
    value_preview, selected_text, actions, states = _inspect_element_patterns_and_states(
        element,
        uia_mod=uia_mod,
        is_password=is_password,
        max_value_chars=max_value_chars,
    )
    if is_password:
        value_preview = None
        selected_text = None

    is_editable = control_type in _EDITABLE_CONTROL_TYPES or "set_value" in actions
    rect = _read_bounding_rect(element)

    return UIElementNode(
        name=name,
        role=role,
        control_type=control_type,
        automation_id=automation_id,
        class_name=class_name,
        enabled=enabled,
        is_password=is_password,
        is_editable=is_editable,
        has_focus=focus_state,
        is_offscreen=is_offscreen,
        value=value_preview,
        selected_text=selected_text,
        rect=rect,
        supported_actions=actions,
        states=states,
    )


def _walk_structured_elements(
    automation: Any,
    root: Any,
    *,
    uia_mod: Any = None,
    max_nodes: int = MAX_NODES,
    max_depth: int = MAX_DEPTH,
    max_buttons: int = MAX_VISIBLE_BUTTONS,
    max_elements: int = MAX_STRUCTURED_ELEMENTS,
    max_value_chars: int = MAX_STRUCTURED_VALUE_CHARS,
    include_offscreen: bool = False,
) -> tuple[list[str], bool, list[UIElementNode], list[Any]]:
    """Percorre BFS limitado coletando botões, diálogos e nós compactos para percepção."""
    buttons: list[str] = []
    seen_buttons: set[str] = set()
    has_modal_dialog = False
    elements: list[UIElementNode] = []
    raw_elements: list[Any] = []

    walker = _safe_attr(automation, "ControlViewWalker", None)
    if walker is None or root is None:
        return buttons, False, elements, raw_elements

    get_first = getattr(walker, "GetFirstChildElement", None)
    get_next = getattr(walker, "GetNextSiblingElement", None)
    if not callable(get_first) or not callable(get_next):
        return buttons, False, elements, raw_elements

    queue: list[tuple[Any, int]] = [(root, 0)]
    visited = 0

    while queue and visited < max_nodes:
        node, depth = queue.pop(0)
        visited += 1

        raw_ct = _safe_attr(node, "CurrentControlType", "")
        ct_label = _control_type_label(raw_ct)

        if depth > 0 and _blocks_window(root, node, depth, ct_label):
            has_modal_dialog = True

        if ct_label == "Button" and len(buttons) < max_buttons:
            btn_name = str(_safe_attr(node, "CurrentName", "") or "").strip()
            if btn_name and btn_name.casefold() not in seen_buttons:
                seen_buttons.add(btn_name.casefold())
                buttons.append(btn_name)

        if depth > 0 and len(elements) < max_elements:
            is_offscreen = bool(_safe_attr(node, "CurrentIsOffscreen", False))
            if include_offscreen or not is_offscreen:
                if ct_label == "Text" and _safe_attr(node, "CurrentAutomationId", "") == "CalculatorResults":
                    # O visor é um indicador de resultado, nunca um alvo de interação.
                    elements.append(UIElementNode(role="text", automation_id="CalculatorResults",
                                                   name=str(_safe_attr(node, "CurrentName", ""))[:160]))
                    raw_elements.append(node)
                elif ct_label in _ACTIONABLE_CONTROL_TYPES or ct_label in {"Tab", "List", "Table", "Menu"}:
                    el_node = _build_element_node(
                        node,
                        uia_mod=uia_mod,
                        max_value_chars=max_value_chars,
                    )
                    if el_node.name or el_node.automation_id or el_node.supported_actions or el_node.has_focus:
                        elements.append(el_node)
                        raw_elements.append(node)

        if depth >= max_depth or visited >= max_nodes:
            continue

        try:
            child = get_first(node)
        except Exception:
            child = None

        while child is not None and (visited + len(queue)) < max_nodes:
            queue.append((child, depth + 1))
            try:
                child = get_next(child)
            except Exception:
                break

    return buttons, has_modal_dialog, elements, raw_elements


def _classify_coverage(
    title: str,
    focused: UIElementSnapshot | None,
) -> CoverageLevel:
    if focused is None:
        return "limited"
    if focused.value_preview is not None or focused.selected_text is not None:
        return "full"
    is_generic_container = focused.control_type in _GENERIC_CONTAINER_TYPES and (
        not focused.automation_id and (not focused.name or focused.name == title)
    )
    if is_generic_container:
        return "limited"
    return "partial"


def _get_foreground_window_info(hwnd: int | None = None) -> tuple[int, str, str]:
    """Retorna `(hwnd, title, process_name)` da janela ativa (ou do `hwnd` informado)."""
    if sys.platform != "win32":
        return 0, "", ""
    user32 = ctypes.windll.user32
    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    if not target_hwnd:
        return 0, "", ""

    length = int(user32.GetWindowTextLengthW(target_hwnd) or 0)
    buf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(target_hwnd, buf, len(buf))
    title = buf.value.strip()

    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(target_hwnd, ctypes.byref(pid))
    process_name = ""
    if pid.value:
        try:
            process_name = psutil.Process(int(pid.value)).name()
        except Exception:
            process_name = ""
    return target_hwnd, title, process_name


@contextmanager
def _com_session() -> Iterator[Any]:
    """Inicializa COM com segurança na thread atual e libera ao sair."""
    if sys.platform != "win32":
        raise OSError("UI Automation disponível apenas no Windows.")
    import comtypes  # type: ignore[import-not-found]

    initialized = False
    try:
        comtypes.CoInitialize()
        initialized = True
    except OSError:
        # RPC_E_CHANGED_MODE ou COM já inicializado nesta thread em outro apartment.
        initialized = False
    try:
        yield comtypes
    finally:
        if initialized:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def _load_uia_module() -> Any:
    """Carrega o módulo tipado de `UIAutomationCore.dll` via comtypes (com cache)."""
    global _UIA_CLIENT_MODULE, _UIA_MODULE_ATTEMPTED
    if _UIA_MODULE_ATTEMPTED:
        return _UIA_CLIENT_MODULE
    _UIA_MODULE_ATTEMPTED = True
    import comtypes.client  # type: ignore[import-not-found]

    _UIA_CLIENT_MODULE = comtypes.client.GetModule("UIAutomationCore.dll")
    return _UIA_CLIENT_MODULE


def _create_default_automation() -> tuple[Any, Any]:
    """Retorna `(automation, uia_module)` usando `comtypes`."""
    import comtypes.client  # type: ignore[import-not-found]

    uia_mod = _load_uia_module()
    automation = comtypes.client.CreateObject(
        uia_mod.CUIAutomation,
        interface=uia_mod.IUIAutomation,
    )
    return automation, uia_mod


def inspect_active_window(
    hwnd: int | None = None,
    *,
    automation_factory: Callable[[], tuple[Any, Any]] | None = None,
    window_info_provider: Callable[[int | None], tuple[int, str, str]] | None = None,
    max_nodes: int = MAX_NODES,
    max_depth: int = MAX_DEPTH,
    max_buttons: int = MAX_VISIBLE_BUTTONS,
) -> UIWindowSnapshot:
    """Inspeciona a janela ativa via UI Automation em modo estritamente somente leitura.

    Nunca lança exceção em caso de indisponibilidade do `comtypes` ou falhas COM:
    retorna `UIWindowSnapshot(coverage="none", notes=...)`.
    """
    info_fn = window_info_provider or _get_foreground_window_info
    try:
        target_hwnd, title, process_name = info_fn(hwnd)
    except Exception as exc:
        return UIWindowSnapshot(
            coverage="none",
            notes=f"Falha ao obter janela ativa: {exc}",
        )

    if automation_factory is not None:
        return _inspect_with_factory(
            target_hwnd,
            title,
            process_name,
            automation_factory=automation_factory,
            max_nodes=max_nodes,
            max_depth=max_depth,
            max_buttons=max_buttons,
        )

    try:
        with _com_session():
            return _inspect_with_factory(
                target_hwnd,
                title,
                process_name,
                automation_factory=_create_default_automation,
                max_nodes=max_nodes,
                max_depth=max_depth,
                max_buttons=max_buttons,
            )
    except ImportError as exc:
        return UIWindowSnapshot(
            hwnd=target_hwnd,
            title=title,
            process_name=process_name,
            coverage="none",
            notes=f"comtypes indisponível: {exc}",
        )
    except OSError as exc:
        return UIWindowSnapshot(
            hwnd=target_hwnd,
            title=title,
            process_name=process_name,
            coverage="none",
            notes=f"Falha COM/SO ao inicializar UI Automation: {exc}",
        )
    except Exception as exc:
        return UIWindowSnapshot(
            hwnd=target_hwnd,
            title=title,
            process_name=process_name,
            coverage="none",
            notes=f"UI Automation indisponível: {exc}",
        )


def _inspect_with_factory(
    target_hwnd: int,
    title: str,
    process_name: str,
    *,
    automation_factory: Callable[[], tuple[Any, Any]],
    max_nodes: int,
    max_depth: int,
    max_buttons: int,
) -> UIWindowSnapshot:
    try:
        automation, uia_mod = automation_factory()
    except Exception as exc:
        return UIWindowSnapshot(
            hwnd=target_hwnd,
            title=title,
            process_name=process_name,
            coverage="none",
            notes=f"Falha ao criar cliente UI Automation: {exc}",
        )

    try:
        root = None
        if target_hwnd and hasattr(automation, "ElementFromHandle"):
            try:
                root = automation.ElementFromHandle(target_hwnd)
            except Exception:
                root = None

        focused_raw = None
        if hasattr(automation, "GetFocusedElement"):
            try:
                focused_raw = automation.GetFocusedElement()
            except Exception:
                focused_raw = None

        focused_snapshot = (
            _snapshot_element(focused_raw, uia_mod=uia_mod, has_focus=True)
            if focused_raw is not None
            else None
        )

        visible_buttons, has_modal_dialog = _walk_buttons_and_dialogs(
            automation,
            root,
            max_nodes=max_nodes,
            max_depth=max_depth,
            max_buttons=max_buttons,
        )

        coverage = _classify_coverage(title, focused_snapshot)
        note: str | None = None
        if focused_snapshot is not None and focused_snapshot.is_password:
            note = "Campo de senha detectado: conteúdo e seleção bloqueados."
        elif coverage == "limited":
            note = "Árvore UIA limitada (comum em apps Flutter/customizados)."

        return UIWindowSnapshot(
            hwnd=target_hwnd,
            title=title,
            process_name=process_name,
            focused_element=focused_snapshot,
            has_modal_dialog=has_modal_dialog,
            visible_buttons=visible_buttons,
            coverage=coverage,
            notes=note,
        )
    except Exception as exc:
        return UIWindowSnapshot(
            hwnd=target_hwnd,
            title=title,
            process_name=process_name,
            coverage="none",
            notes=f"Erro ao consultar UI Automation: {exc}",
        )


def inspect_window_elements(
    hwnd: int | None = None,
    *,
    automation_factory: Callable[[], tuple[Any, Any]] | None = None,
    window_info_provider: Callable[[int | None], tuple[int, str, str]] | None = None,
    max_nodes: int = MAX_NODES,
    max_depth: int = 8,
    max_buttons: int = MAX_VISIBLE_BUTTONS,
    max_elements: int = MAX_STRUCTURED_ELEMENTS,
    max_value_chars: int = MAX_STRUCTURED_VALUE_CHARS,
    include_offscreen: bool = False,
) -> UIWindowElementsResult:
    """Inspeciona janela ativa retornando snapshot + lista compacta de elementos UIA."""
    info_fn = window_info_provider or _get_foreground_window_info
    try:
        target_hwnd, title, process_name = info_fn(hwnd)
    except Exception as exc:
        return UIWindowElementsResult(
            snapshot=UIWindowSnapshot(
                coverage="none",
                notes=f"Falha ao obter janela ativa: {exc}",
            )
        )

    def _run(factory: Callable[[], tuple[Any, Any]]) -> UIWindowElementsResult:
        try:
            automation, uia_mod = factory()
        except Exception as exc:
            return UIWindowElementsResult(
                snapshot=UIWindowSnapshot(
                    hwnd=target_hwnd,
                    title=title,
                    process_name=process_name,
                    coverage="none",
                    notes=f"Falha ao criar cliente UI Automation: {exc}",
                )
            )
        try:
            root = None
            if target_hwnd and hasattr(automation, "ElementFromHandle"):
                try:
                    root = automation.ElementFromHandle(target_hwnd)
                except Exception:
                    root = None
            focused_raw = None
            if hasattr(automation, "GetFocusedElement"):
                try:
                    focused_raw = automation.GetFocusedElement()
                except Exception:
                    focused_raw = None
            focused_snapshot = (
                _snapshot_element(focused_raw, uia_mod=uia_mod, has_focus=True)
                if focused_raw is not None
                else None
            )
            visible_buttons, has_modal_dialog, elements, raw_elements = _walk_structured_elements(
                automation,
                root,
                uia_mod=uia_mod,
                max_nodes=max_nodes,
                max_depth=max_depth,
                max_buttons=max_buttons,
                max_elements=max_elements,
                max_value_chars=max_value_chars,
                include_offscreen=include_offscreen,
            )
            coverage = _classify_coverage(title, focused_snapshot)
            if coverage == "limited" and any(e.supported_actions for e in elements):
                coverage = "partial"
            note: str | None = None
            if focused_snapshot is not None and focused_snapshot.is_password:
                note = "Campo de senha detectado: conteúdo e seleção bloqueados."
            elif coverage == "limited":
                note = "Árvore UIA limitada (comum em apps Flutter/customizados)."
            snap = UIWindowSnapshot(
                hwnd=target_hwnd,
                title=title,
                process_name=process_name,
                focused_element=focused_snapshot,
                has_modal_dialog=has_modal_dialog,
                visible_buttons=visible_buttons,
                coverage=coverage,
                notes=note,
            )
            return UIWindowElementsResult(snapshot=snap, elements=elements, raw_elements=raw_elements)
        except Exception as exc:
            return UIWindowElementsResult(
                snapshot=UIWindowSnapshot(
                    hwnd=target_hwnd,
                    title=title,
                    process_name=process_name,
                    coverage="none",
                    notes=f"Erro ao consultar UI Automation: {exc}",
                )
            )

    if automation_factory is not None:
        return _run(automation_factory)

    try:
        with _com_session():
            return _run(_create_default_automation)
    except Exception as exc:
        return UIWindowElementsResult(
            snapshot=UIWindowSnapshot(
                hwnd=target_hwnd,
                title=title,
                process_name=process_name,
                coverage="none",
                notes=f"UI Automation indisponível: {exc}",
            )
        )


__all__ = [
    "CoverageLevel",
    "MAX_DEPTH",
    "MAX_NODES",
    "MAX_STRUCTURED_ELEMENTS",
    "MAX_STRUCTURED_VALUE_CHARS",
    "MAX_VALUE_PREVIEW_CHARS",
    "MAX_VISIBLE_BUTTONS",
    "UIA_EXPAND_COLLAPSE_PATTERN_ID",
    "UIA_INVOKE_PATTERN_ID",
    "UIA_SCROLL_PATTERN_ID",
    "UIA_SELECTION_ITEM_PATTERN_ID",
    "UIA_SELECTION_PATTERN_ID",
    "UIA_TEXT_PATTERN_ID",
    "UIA_TOGGLE_PATTERN_ID",
    "UIA_VALUE_PATTERN_ID",
    "UIElementNode",
    "UIElementRect",
    "UIElementSnapshot",
    "UIWindowElementsResult",
    "UIWindowSnapshot",
    "inspect_active_window",
    "inspect_window_elements",
]
