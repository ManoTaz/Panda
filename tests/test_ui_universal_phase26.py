"""Testes unitários da Etapa 2.6 — Interação universal de interfaces."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from panda.actions.ui_universal import register_ui_universal_actions
from panda.ai.tool_catalog import select_tools
from panda.registry.autonomy import AutonomyLevel, PermissionScope
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.services.perception import CaptureFrame, HybridPerceptionService
from panda.services.ui_actions import UniversalUIActionService
from panda.services.ui_automation import (
    UIA_INVOKE_PATTERN_ID,
    UIA_SELECTION_ITEM_PATTERN_ID,
    UIA_TOGGLE_PATTERN_ID,
    UIA_VALUE_PATTERN_ID,
    UIElementNode,
    UIElementRect,
    UIWindowElementsResult,
    UIWindowSnapshot,
)
from panda.verification import VerificationStatus
from panda.vision_ocr import OCRBox, OCRLayout, OCRLine


class _FakeInvoke:
    def __init__(self) -> None:
        self.calls = 0

    def Invoke(self) -> None:
        self.calls += 1


class _FakeToggle:
    def __init__(self) -> None:
        self.calls = 0

    def Toggle(self) -> None:
        self.calls += 1


class _FakeSelect:
    def __init__(self) -> None:
        self.calls = 0

    def Select(self) -> None:
        self.calls += 1


class _FakeValue:
    def __init__(self, initial: str = "") -> None:
        self.value = initial
        self.calls = 0

    def SetValue(self, value: str) -> None:
        self.calls += 1
        self.value = value


@dataclass
class _FakeRawElement:
    patterns: dict[int, Any] = field(default_factory=dict)

    def GetCurrentPattern(self, pattern_id: int) -> Any:
        if pattern_id in self.patterns:
            return self.patterns[pattern_id]
        raise RuntimeError("unsupported")


def _make_service(
    *,
    hwnd: int = 100,
    process_name: str = "testapp.exe",
    nodes: list[UIElementNode] | None = None,
    raws: list[Any] | None = None,
    hwnd_state: list[int] | None = None,
    mouse_calls: list[tuple[int, int, str, int]] | None = None,
) -> UniversalUIActionService:
    cur_hwnd = hwnd_state if hwnd_state is not None else [hwnd]
    elements = nodes or []
    raw_list = raws or []

    def _inspector(_hwnd):
        return UIWindowElementsResult(
            snapshot=UIWindowSnapshot(
                hwnd=cur_hwnd[0],
                title="App de Teste",
                process_name=process_name,
                coverage="full" if elements else "limited",
            ),
            elements=elements,
            raw_elements=raw_list,
        )

    def _ocr(_img, *, origin_x=0, origin_y=0, dpi_scale=1.0):
        line = OCRLine("Exportar", 100, 50, 80, 20, (OCRBox("Exportar", 100, 50, 80, 20),))
        return OCRLayout(lines=(line,), text="Exportar", readable=True, origin_x=origin_x, origin_y=origin_y, dpi_scale=dpi_scale)

    perception = HybridPerceptionService(
        uia_inspector=_inspector,
        ocr_extractor=_ocr,
        capture_provider=lambda _hwnd: CaptureFrame(image=object(), origin_x=0, origin_y=0, dpi_scale=1.0),
    )
    return UniversalUIActionService(
        perception,
        hwnd_provider=lambda: cur_hwnd[0],
        mouse_click_fn=(lambda x, y, b, c: mouse_calls.append((x, y, b, c))) if mouse_calls is not None else None,
        sleep_fn=lambda _s: None,
    )


def test_native_uia_patterns_click_toggle_select_and_set_value():
    inv = _FakeInvoke()
    tog = _FakeToggle()
    sel = _FakeSelect()
    val = _FakeValue("100")

    nodes = [
        UIElementNode(name="Criar", role="button", supported_actions=("invoke",), rect=UIElementRect(10, 20, 100, 40)),
        UIElementNode(name="Transparente", role="checkbox", supported_actions=("toggle",), states={"checked": True}),
        UIElementNode(name="Avançado", role="tabitem", supported_actions=("select",)),
        UIElementNode(name="Largura", role="textbox", value="100", supported_actions=("set_value",)),
    ]
    raws = [
        _FakeRawElement({UIA_INVOKE_PATTERN_ID: inv}),
        _FakeRawElement({UIA_TOGGLE_PATTERN_ID: tog}),
        _FakeRawElement({UIA_SELECTION_ITEM_PATTERN_ID: sel}),
        _FakeRawElement({UIA_VALUE_PATTERN_ID: val}),
    ]
    mouse_calls: list[tuple[int, int, str, int]] = []
    svc = _make_service(nodes=nodes, raws=raws, mouse_calls=mouse_calls)
    scope = PermissionScope(authorized_apps=frozenset({"testapp.exe"}), autonomy_level=AutonomyLevel.SUPERVISED)

    assert svc.inspect_window(scope=scope).verified is True
    assert svc.click_element("element_01", scope=scope).verified is True
    assert inv.calls == 1
    assert mouse_calls == []  # nunca usou mouse quando InvokePattern estava disponível

    # Checkbox já marcado com desired_state=True não alterna desnecessariamente.
    svc.inspect_window(scope=scope, force_refresh=True)
    res_tog = svc.toggle_checkbox("element_02", desired_state=True, scope=scope)
    assert res_tog.verified is True and tog.calls == 0

    svc.inspect_window(scope=scope, force_refresh=True)
    assert svc.select_tab("element_03", scope=scope).verified is True and sel.calls == 1

    # Campo sensível exige permissão pré-autorizada ou confirmação.
    svc.inspect_window(scope=scope, force_refresh=True)
    wait_res = svc.set_text_field("element_04", "1920", scope=scope)
    assert wait_res.status == VerificationStatus.WAITING

    scope_ok = PermissionScope(
        authorized_apps=frozenset({"testapp.exe"}),
        granted_permissions={"set_text_field"},
        autonomy_level=AutonomyLevel.SUPERVISED,
    )
    ok_res = svc.set_text_field("element_04", "1920", scope=scope_ok)
    assert ok_res.verified is True and val.calls == 1 and val.value == "1920"


def test_stale_reference_and_password_are_blocked():
    hwnd_state = [100]
    val = _FakeValue("segredo")
    nodes = [
        UIElementNode(name="Senha", role="textbox", is_password=True),
        UIElementNode(name="OK", role="button", supported_actions=("invoke",)),
    ]
    raws = [_FakeRawElement({UIA_VALUE_PATTERN_ID: val}), _FakeRawElement({UIA_INVOKE_PATTERN_ID: _FakeInvoke()})]
    svc = _make_service(nodes=nodes, raws=raws, hwnd_state=hwnd_state)
    svc.inspect_window()

    # Senha bloqueada mesmo se pedir set_text_field.
    pw_res = svc.set_text_field("element_01", "1234")
    assert pw_res.status == VerificationStatus.FAILED and val.calls == 0

    # Mudança de foco invalida element_02.
    hwnd_state[0] = 999
    stale_res = svc.click_element("element_02")
    assert stale_res.status == VerificationStatus.FAILED and stale_res.recoverable is True


def test_wait_for_element_retries_observation_only_and_locate_text_uses_ocr():
    calls = 0

    def _dynamic_inspector(_hwnd):
        nonlocal calls
        calls += 1
        enabled = calls >= 3
        return UIWindowElementsResult(
            snapshot=UIWindowSnapshot(hwnd=10, title="App", process_name="app.exe", coverage="full" if enabled else "limited"),
            elements=[UIElementNode(name="Confirmar", role="button", enabled=enabled, supported_actions=("invoke",))],
        )

    perception = HybridPerceptionService(
        uia_inspector=_dynamic_inspector,
        ocr_extractor=lambda _img, **kw: OCRLayout(
            lines=(OCRLine("Exportar", 200, 100, 80, 20, (OCRBox("Exportar", 200, 100, 80, 20),)),),
            text="Exportar",
            readable=True,
            origin_x=kw.get("origin_x", 0),
            origin_y=kw.get("origin_y", 0),
            dpi_scale=kw.get("dpi_scale", 1.0),
        ),
        capture_provider=lambda _hwnd: CaptureFrame(image=object(), origin_x=-1920, origin_y=0, dpi_scale=1.0),
    )
    svc = UniversalUIActionService(perception, hwnd_provider=lambda: 10, sleep_fn=lambda _s: None)
    wait_res = svc.wait_for_element(name="Confirmar", timeout_s=2.0, poll_interval_s=0.0)
    assert wait_res.verified is True
    assert calls == 3

    # locate_text encontra texto via OCR com coords globais (monitor negativo).
    loc = svc.locate_text("Exportar")
    assert loc.verified is True
    assert loc.data["matches"][0]["screen_center"] == [-1920 + 240, 110]


def test_registry_and_tool_catalog_isolation():
    reg = FunctionRegistry()
    deps = ActionDependencies(
        config=None,  # type: ignore[arg-type]
        db=None,  # type: ignore[arg-type]
        settings_repo=None,  # type: ignore[arg-type]
        apps_repo=None,  # type: ignore[arg-type]
        sites_repo=None,  # type: ignore[arg-type]
        routines_repo=None,  # type: ignore[arg-type]
        history_repo=None,  # type: ignore[arg-type]
        registry=reg,
        confirmation_gate=None,  # type: ignore[arg-type]
        ui_action_service=_make_service(),
    )
    register_ui_universal_actions(reg, deps)
    assert "click_element" in reg
    assert "set_text_field" in reg
    assert reg.get("set_text_field").requires_confirmation is True

    tools = [{"function": {"name": s.name}} for s in reg.list_specs()] + [
        {"function": {"name": "open_app"}},
        {"function": {"name": "change_volume"}},
    ]

    # Comandos simples NÃO devem receber ferramentas universais de UI.
    simple_vol = {t["function"]["name"] for t in select_tools("aumenta o volume", tools)}
    simple_app = {t["function"]["name"] for t in select_tools("abra o Spotify", tools)}
    assert "click_element" not in simple_vol
    assert "click_element" not in simple_app

    # Pedido de interface DEVE expor o domínio ui_universal.
    ui_sel = {t["function"]["name"] for t in select_tools("clica no botão Criar", tools)}
    assert "click_element" in ui_sel
    assert "inspect_window" in ui_sel
