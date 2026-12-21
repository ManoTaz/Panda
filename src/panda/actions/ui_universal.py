"""Ações universais de observação, interação e sincronização de interface (Etapa 2.6)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from panda.registry.autonomy import AutonomyLevel, PermissionScope
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.services.ui_actions import UIActionResult, UniversalUIActionService


class _StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InspectWindowArgs(_StrictArgs):
    allow_ocr: bool = True
    force_refresh: bool = False


class FindElementArgs(_StrictArgs):
    name: str | None = Field(default=None, max_length=120)
    role: str | None = Field(default=None, max_length=40)
    supported_action: str | None = Field(default=None, max_length=40)
    refresh: bool = False


class EmptyUIArgs(_StrictArgs):
    pass


class ElementIdArgs(_StrictArgs):
    element_id: str = Field(..., min_length=1, max_length=40)
    window_id: str | None = Field(default=None, max_length=40)


class LocateTextArgs(_StrictArgs):
    query: str = Field(..., min_length=1, max_length=160)
    refresh: bool = True


class ToggleCheckboxArgs(_StrictArgs):
    element_id: str = Field(..., min_length=1, max_length=40)
    desired_state: bool | None = None
    window_id: str | None = Field(default=None, max_length=40)


class SetTextFieldArgs(_StrictArgs):
    element_id: str = Field(..., min_length=1, max_length=40)
    value: str = Field(..., max_length=2000)
    window_id: str | None = Field(default=None, max_length=40)


class ScrollUIArgs(_StrictArgs):
    element_id: str | None = Field(default=None, max_length=40)
    direction: Literal["up", "down", "left", "right"] = "down"
    amount: int = Field(default=3, ge=1, le=10)
    window_id: str | None = Field(default=None, max_length=40)


class WaitForElementArgs(_StrictArgs):
    name: str | None = Field(default=None, max_length=120)
    role: str | None = Field(default=None, max_length=40)
    timeout_s: float = Field(default=3.0, ge=0.1, le=15.0)


class VerifyUIResultArgs(_StrictArgs):
    expected_text: str | None = Field(default=None, max_length=200)
    element_id: str | None = Field(default=None, max_length=40)


def _to_action_result(res: UIActionResult) -> ActionResult:
    return ActionResult(
        success=res.success,
        verified=res.verified,
        message=res.message,
        data=res.to_dict(),
        error_code=None if res.success else res.status.value,
    )


def _resolve_service(deps: ActionDependencies) -> UniversalUIActionService:
    svc = deps.ui_action_service
    if svc is None:
        svc = UniversalUIActionService(deps.perception_service)
        deps.ui_action_service = svc
    return svc


def _current_level(deps: ActionDependencies) -> AutonomyLevel:
    cfg = deps.config
    raw = getattr(cfg, "autonomy_level", 2) if cfg is not None else 2
    try:
        return AutonomyLevel(int(raw))
    except (ValueError, TypeError):
        return AutonomyLevel.SUPERVISED


def _default_scope(deps: ActionDependencies, action_name: str, *, confirmed: bool = False) -> PermissionScope:
    granted = {action_name} if confirmed else set()
    return PermissionScope(
        granted_permissions=granted,
        autonomy_level=_current_level(deps),
    )


def register_ui_universal_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Registra ferramentas genéricas de observação, interação e sincronização de UI."""

    def handle_inspect_window(args: InspectWindowArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).inspect_window(
                allow_ocr=args.allow_ocr,
                force_refresh=args.force_refresh,
            )
        )

    def handle_find_element(args: FindElementArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).find_element(
                name=args.name,
                role=args.role,
                supported_action=args.supported_action,
                refresh=args.refresh,
            )
        )

    def handle_get_focused(_args: EmptyUIArgs) -> ActionResult:
        return _to_action_result(_resolve_service(deps).get_focused_element())

    def handle_get_state(args: ElementIdArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).get_element_state(args.element_id, window_id=args.window_id)
        )

    def handle_locate_text(args: LocateTextArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).locate_text(args.query, refresh=args.refresh)
        )

    def handle_click(args: ElementIdArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).click_element(
                args.element_id,
                window_id=args.window_id,
                scope=_default_scope(deps, "click_element"),
            )
        )

    def handle_toggle(args: ToggleCheckboxArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).toggle_checkbox(
                args.element_id,
                desired_state=args.desired_state,
                window_id=args.window_id,
                scope=_default_scope(deps, "toggle_checkbox"),
            )
        )

    def handle_select_tab(args: ElementIdArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).select_tab(
                args.element_id,
                window_id=args.window_id,
                scope=_default_scope(deps, "select_tab"),
            )
        )

    def handle_set_text_field(args: SetTextFieldArgs) -> ActionResult:
        # requires_confirmation=True já exige aprovação explícita do usuário antes de chegar aqui.
        return _to_action_result(
            _resolve_service(deps).set_text_field(
                args.element_id,
                args.value,
                window_id=args.window_id,
                scope=_default_scope(deps, "set_text_field", confirmed=True),
            )
        )

    def handle_scroll(args: ScrollUIArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).scroll(
                args.element_id,
                direction=args.direction,
                amount=args.amount,
                window_id=args.window_id,
                scope=_default_scope(deps, "scroll"),
            )
        )

    def handle_wait(args: WaitForElementArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).wait_for_element(
                name=args.name,
                role=args.role,
                timeout_s=args.timeout_s,
            )
        )

    def handle_verify(args: VerifyUIResultArgs) -> ActionResult:
        return _to_action_result(
            _resolve_service(deps).verify_result(
                expected_text=args.expected_text,
                element_id=args.element_id,
            )
        )

    registry.register(
        name="inspect_window",
        description="Inspeciona os elementos estruturados da janela ativa (UIA, com fallback OCR).",
        args_model=InspectWindowArgs,
        handler=handle_inspect_window,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="find_element",
        description="Localiza elementos (botão, campo, checkbox, aba) na janela ativa por nome ou papel.",
        args_model=FindElementArgs,
        handler=handle_find_element,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="get_focused_element",
        description="Retorna informações seguras do controle atualmente focado.",
        args_model=EmptyUIArgs,
        handler=handle_get_focused,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="get_element_state",
        description="Consulta o estado atual de um elemento temporário previamente observado.",
        args_model=ElementIdArgs,
        handler=handle_get_state,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="locate_text",
        description="Localiza texto visível e coordenadas na janela via OCR espacial.",
        args_model=LocateTextArgs,
        handler=handle_locate_text,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="click_element",
        description="Aciona um elemento observado priorizando InvokePattern nativo da UIA.",
        args_model=ElementIdArgs,
        handler=handle_click,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="toggle_checkbox",
        description="Marca, desmarca ou alterna uma caixa de seleção via TogglePattern nativo.",
        args_model=ToggleCheckboxArgs,
        handler=handle_toggle,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="select_tab",
        description="Seleciona uma aba/opção ou expande um menu via padrão nativo UIA.",
        args_model=ElementIdArgs,
        handler=handle_select_tab,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="set_text_field",
        description="Define o texto de um campo via ValuePattern (exige confirmação; bloqueia senhas).",
        args_model=SetTextFieldArgs,
        handler=handle_set_text_field,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=True,
        category="ui_universal",
    )
    registry.register(
        name="scroll_ui",
        description="Rola um painel ou a janela atual na direção informada.",
        args_model=ScrollUIArgs,
        handler=handle_scroll,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="wait_for_element",
        description="Aguarda um elemento aparecer ou ficar habilitado repetindo apenas observação.",
        args_model=WaitForElementArgs,
        handler=handle_wait,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )
    registry.register(
        name="verify_ui_result",
        description="Confirma um resultado esperado na interface atual.",
        args_model=VerifyUIResultArgs,
        handler=handle_verify,
        safety_level=SafetyLevel.SAFE,
        category="ui_universal",
    )


__all__ = ["register_ui_universal_actions"]
