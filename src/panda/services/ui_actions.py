"""Execução segura de interações universais de interface (Etapa 2.6).

Prioriza padrões nativos de UI Automation (`Invoke`, `Value`, `SelectionItem`,
`Toggle`, `ExpandCollapse`, `Scroll`), valida imediatamente janela/escopo/permissões
antes de agir, invalida referências obsoletas e nunca repete ações não-idempotentes.
"""

from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from panda.registry.autonomy import (
    AutonomyLevel,
    InputSafetyTracker,
    OperationRisk,
    PermissionGuard,
    PermissionScope,
    active_input_tracker,
)
from panda.services.perception import HybridPerceptionService, PerceptionResult
from panda.services.ui_automation import (
    UIA_EXPAND_COLLAPSE_PATTERN_ID,
    UIA_INVOKE_PATTERN_ID,
    UIA_SCROLL_PATTERN_ID,
    UIA_SELECTION_ITEM_PATTERN_ID,
    UIA_TOGGLE_PATTERN_ID,
    UIA_VALUE_PATTERN_ID,
    _try_get_pattern,
)
from panda.services.ui_session import UISessionElement
from panda.verification import (
    VerificationOutcome,
    VerificationStatus,
    should_auto_retry,
)
from panda.vision_ocr import locate_text as ocr_locate_text

InteractionMethod = Literal["uia_pattern", "mouse", "keyboard", "none"]


def _default_foreground_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    try:
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


@dataclass(frozen=True)
class UIActionResult:
    """Resultado estruturado de uma operação universal de observação/interação."""

    status: VerificationStatus
    message: str
    method: InteractionMethod = "none"
    observed_evidence: str = ""
    expected_result: str = ""
    obtained_result: str = ""
    recoverable: bool = False
    needs_intervention: bool = False
    duplication_risk: bool = False
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def success(self) -> bool:
        return self.status in {VerificationStatus.VERIFIED, VerificationStatus.SENT}

    @property
    def verified(self) -> bool:
        return self.status == VerificationStatus.VERIFIED

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status.value,
            "method": self.method,
            "recoverable": self.recoverable,
            "needs_intervention": self.needs_intervention,
            "duplication_risk": self.duplication_risk,
        }
        if self.observed_evidence:
            payload["observed_evidence"] = self.observed_evidence
        if self.expected_result:
            payload["expected_result"] = self.expected_result
        if self.obtained_result:
            payload["obtained_result"] = self.obtained_result
        if self.data:
            payload.update(self.data)
        return payload


class UniversalUIActionService:
    """Camada segura para observar, interagir e sincronizar com interfaces genéricas."""

    def __init__(
        self,
        perception: HybridPerceptionService | None = None,
        *,
        permission_guard: PermissionGuard | None = None,
        input_tracker: InputSafetyTracker | None = None,
        hwnd_provider: Callable[[], int] | None = None,
        mouse_click_fn: Callable[[int, int, str, int], None] | None = None,
        scroll_fn: Callable[[int, int, str, int], None] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.perception = perception or HybridPerceptionService()
        self.guard = permission_guard or PermissionGuard(default_level=AutonomyLevel.SUPERVISED)
        self.input_tracker = input_tracker or active_input_tracker
        self._hwnd_provider = hwnd_provider or _default_foreground_hwnd
        self._mouse_click_fn = mouse_click_fn
        self._scroll_fn = scroll_fn
        self._sleep = sleep_fn
        self._clock = clock

    # ── Observação ────────────────────────────────────────────────────────────

    def inspect_window(
        self,
        *,
        allow_ocr: bool = True,
        allow_vision: bool = False,
        force_refresh: bool = False,
        scope: PermissionScope | None = None,
    ) -> UIActionResult:
        allowed = scope.authorized_apps if scope and scope.authorized_apps else None
        try:
            obs: PerceptionResult = self.perception.observe(
                None,
                allow_ocr=allow_ocr,
                allow_vision=allow_vision,
                force_refresh=force_refresh,
                allowed_processes=allowed,
            )
        except PermissionError as exc:
            return UIActionResult(
                status=VerificationStatus.FAILED,
                message=str(exc),
                needs_intervention=True,
            )
        return UIActionResult(
            status=VerificationStatus.VERIFIED if obs.window_snapshot.coverage != "none" else VerificationStatus.INCONCLUSIVE,
            message=f"Janela observada via {obs.level} ({len(obs.session_snapshot.elements) if obs.session_snapshot else 0} elementos).",
            observed_evidence=f"coverage={obs.window_snapshot.coverage};level={obs.level}",
            needs_intervention=obs.requires_disambiguation,
            data=obs.to_model_dict(),
        )

    def find_element(
        self,
        *,
        name: str | None = None,
        role: str | None = None,
        supported_action: str | None = None,
        refresh: bool = False,
    ) -> UIActionResult:
        if refresh or self.perception.sessions.active_snapshot is None:
            self.perception.observe(None, allow_ocr=False, allow_vision=False, force_refresh=refresh)
        matches = self.perception.sessions.find_elements(
            name=name,
            role=role,
            supported_action=supported_action,
            enabled_only=False,
        )
        if not matches:
            return UIActionResult(
                status=VerificationStatus.INCONCLUSIVE,
                message="Nenhum elemento correspondente encontrado na janela observada.",
                recoverable=True,
                data={"elements": []},
            )
        return UIActionResult(
            status=VerificationStatus.VERIFIED,
            message=f"Encontrei {len(matches)} elemento(s) correspondente(s).",
            observed_evidence=f"matches={len(matches)}",
            data={
                "elements": [el.node.to_compact_dict(el.element_id) for el in matches[:15]],
                "window_id": matches[0].window_id,
            },
        )

    def get_focused_element(self) -> UIActionResult:
        obs = self.perception.observe(None, allow_ocr=False, allow_vision=False, force_refresh=True)
        focused = obs.window_snapshot.focused_element
        if focused is None:
            return UIActionResult(
                status=VerificationStatus.INCONCLUSIVE,
                message="Não há elemento focado identificado via UI Automation.",
                data={"focused": None},
            )
        data = {
            "name": focused.name,
            "control_type": focused.control_type,
            "is_enabled": focused.is_enabled,
            "is_password": focused.is_password,
            "is_editable": focused.is_editable,
            "value_preview": None if focused.is_password else focused.value_preview,
        }
        return UIActionResult(
            status=VerificationStatus.VERIFIED,
            message=f"Elemento em foco: {focused.control_type} '{focused.name}'.",
            observed_evidence=f"coverage={obs.window_snapshot.coverage}",
            data={"focused": data},
        )

    def get_element_state(self, element_id: str, *, window_id: str | None = None) -> UIActionResult:
        current_hwnd = self._hwnd_provider() or None
        entry = self.perception.sessions.resolve(element_id, window_id=window_id, current_hwnd=current_hwnd)
        if entry is None:
            return UIActionResult(
                status=VerificationStatus.FAILED,
                message="Referência de elemento inválida ou obsoleta. Observe a janela novamente.",
                recoverable=True,
            )
        return UIActionResult(
            status=VerificationStatus.VERIFIED,
            message=f"Estado de '{entry.node.name or entry.element_id}' obtido.",
            data={"element": entry.node.to_compact_dict(entry.element_id)},
        )

    def locate_text(self, query: str, *, refresh: bool = True) -> UIActionResult:
        obs = self.perception.observe(
            None,
            allow_ocr=True,
            allow_vision=False,
            force_ocr=True,
            force_refresh=refresh,
        )
        if obs.ocr_layout is None:
            return UIActionResult(
                status=VerificationStatus.INCONCLUSIVE,
                message="OCR espacial indisponível para localizar o texto na janela.",
                recoverable=True,
                data={"matches": []},
            )
        lines = ocr_locate_text(obs.ocr_layout, query)
        if not lines:
            return UIActionResult(
                status=VerificationStatus.INCONCLUSIVE,
                message=f"Não localizei '{query}' via OCR na captura atual.",
                recoverable=True,
                data={"matches": []},
            )
        matches = [
            {
                "text": line.text,
                "rect": {"x": line.x, "y": line.y, "width": line.width, "height": line.height},
                "screen_center": list(
                    line.screen_center(
                        origin_x=obs.ocr_layout.origin_x,
                        origin_y=obs.ocr_layout.origin_y,
                        dpi_scale=obs.ocr_layout.dpi_scale,
                    )
                ),
            }
            for line in lines[:10]
        ]
        return UIActionResult(
            status=VerificationStatus.VERIFIED,
            message=f"Localizei {len(matches)} ocorrência(s) de '{query}'.",
            observed_evidence=f"ocr_matches={len(matches)}",
            data={"matches": matches},
        )

    # ── Validação compartilhada antes de interagir ────────────────────────────

    def _validate_target(
        self,
        action_name: str,
        element_id: str,
        *,
        window_id: str | None = None,
        scope: PermissionScope | None = None,
        autonomy_level: AutonomyLevel | None = None,
        risk_override: OperationRisk | None = None,
    ) -> tuple[UISessionElement | None, UIActionResult | None]:
        current_hwnd = self._hwnd_provider() or None
        entry = self.perception.sessions.resolve(
            element_id,
            window_id=window_id,
            current_hwnd=current_hwnd,
            allowed_processes=scope.authorized_apps if scope and scope.authorized_apps else None,
        )
        if entry is None:
            return None, UIActionResult(
                status=VerificationStatus.FAILED,
                message="Referência de elemento inválida, expirada ou janela mudou. Observe novamente.",
                recoverable=True,
                needs_intervention=False,
            )

        decision = self.guard.evaluate(
            action_name,
            target_app=entry.process_name,
            scope=scope,
            autonomy_level=autonomy_level,
            is_password=entry.node.is_password,
            risk_override=risk_override,
        )
        if decision.blocked:
            return None, UIActionResult(
                status=VerificationStatus.FAILED,
                message=decision.reason,
                recoverable=False,
                needs_intervention=True,
            )
        if decision.requires_confirmation:
            return None, UIActionResult(
                status=VerificationStatus.WAITING,
                message=decision.reason,
                recoverable=False,
                needs_intervention=True,
            )

        if not entry.node.enabled:
            return None, UIActionResult(
                status=VerificationStatus.FAILED,
                message=f"O elemento '{entry.node.name or element_id}' está desabilitado.",
                recoverable=True,
                needs_intervention=False,
            )
        return entry, None

    # ── Interações (padrões nativos UIA com fallback controlado) ──────────────

    def click_element(
        self,
        element_id: str,
        *,
        window_id: str | None = None,
        scope: PermissionScope | None = None,
        autonomy_level: AutonomyLevel | None = None,
        allow_mouse_fallback: bool = True,
    ) -> UIActionResult:
        entry, error = self._validate_target(
            "click_element",
            element_id,
            window_id=window_id,
            scope=scope,
            autonomy_level=autonomy_level,
        )
        if error is not None or entry is None:
            return error or UIActionResult(status=VerificationStatus.FAILED, message="Alvo inválido.")

        # Prioridade 1: padrão nativo InvokePattern.
        invoke_pat = _try_get_pattern(entry.raw_element, UIA_INVOKE_PATTERN_ID) if entry.raw_element is not None else None
        if invoke_pat is not None and callable(getattr(invoke_pat, "Invoke", None)):
            try:
                invoke_pat.Invoke()
                self.perception.invalidate(entry.hwnd)
                return UIActionResult(
                    status=VerificationStatus.VERIFIED,
                    message=f"Cliquei em '{entry.node.name or element_id}'.",
                    method="uia_pattern",
                    expected_result=f"invoke:{entry.element_id}",
                    obtained_result="invoked",
                )
            except Exception as exc:
                return UIActionResult(
                    status=VerificationStatus.INCONCLUSIVE,
                    message=f"Tentei acionar '{entry.node.name or element_id}', mas falhou: {exc}",
                    method="uia_pattern",
                    recoverable=False,
                    duplication_risk=True,
                )

        # Fallback controlado: mouse no centro do bounding box (se disponível e autorizado).
        if allow_mouse_fallback and entry.node.rect is not None and self._mouse_click_fn is not None:
            cx = entry.node.rect.x + entry.node.rect.width // 2
            cy = entry.node.rect.y + entry.node.rect.height // 2
            try:
                self.input_tracker.mark_button_down("left")
                self._mouse_click_fn(cx, cy, "left", 1)
            finally:
                self.input_tracker.mark_button_up("left")
            self.perception.invalidate(entry.hwnd)
            return UIActionResult(
                status=VerificationStatus.SENT,
                message=f"Clique enviado para '{entry.node.name or element_id}' via coordenadas.",
                method="mouse",
                duplication_risk=True,
            )

        return UIActionResult(
            status=VerificationStatus.INCONCLUSIVE,
            message=f"O elemento '{entry.node.name or element_id}' não suporta InvokePattern nem clique seguro.",
            recoverable=True,
            needs_intervention=True,
        )

    def toggle_checkbox(
        self,
        element_id: str,
        *,
        desired_state: bool | None = None,
        window_id: str | None = None,
        scope: PermissionScope | None = None,
        autonomy_level: AutonomyLevel | None = None,
    ) -> UIActionResult:
        entry, error = self._validate_target(
            "toggle_checkbox",
            element_id,
            window_id=window_id,
            scope=scope,
            autonomy_level=autonomy_level,
        )
        if error is not None or entry is None:
            return error or UIActionResult(status=VerificationStatus.FAILED, message="Alvo inválido.")

        current_checked = entry.node.states.get("checked")
        if desired_state is not None and isinstance(current_checked, bool) and current_checked == desired_state:
            return UIActionResult(
                status=VerificationStatus.VERIFIED,
                message=f"'{entry.node.name or element_id}' já está {'marcado' if desired_state else 'desmarcado'}.",
                method="uia_pattern",
                expected_result=f"checked={desired_state}",
                obtained_result=f"checked={current_checked}",
            )

        toggle_pat = _try_get_pattern(entry.raw_element, UIA_TOGGLE_PATTERN_ID) if entry.raw_element is not None else None
        if toggle_pat is None or not callable(getattr(toggle_pat, "Toggle", None)):
            return UIActionResult(
                status=VerificationStatus.FAILED,
                message=f"O elemento '{entry.node.name or element_id}' não suporta TogglePattern.",
                recoverable=True,
            )

        try:
            toggle_pat.Toggle()
            self.perception.invalidate(entry.hwnd)
            return UIActionResult(
                status=VerificationStatus.VERIFIED,
                message=f"Alternei o estado de '{entry.node.name or element_id}'.",
                method="uia_pattern",
                expected_result=f"checked={desired_state}" if desired_state is not None else "toggled",
                obtained_result="toggled",
            )
        except Exception as exc:
            return UIActionResult(
                status=VerificationStatus.INCONCLUSIVE,
                message=f"Não consegui confirmar a alternância de '{entry.node.name or element_id}': {exc}",
                method="uia_pattern",
                duplication_risk=True,
            )

    def select_tab(
        self,
        element_id: str,
        *,
        window_id: str | None = None,
        scope: PermissionScope | None = None,
        autonomy_level: AutonomyLevel | None = None,
    ) -> UIActionResult:
        entry, error = self._validate_target(
            "select_tab",
            element_id,
            window_id=window_id,
            scope=scope,
            autonomy_level=autonomy_level,
        )
        if error is not None or entry is None:
            return error or UIActionResult(status=VerificationStatus.FAILED, message="Alvo inválido.")

        sel_pat = _try_get_pattern(entry.raw_element, UIA_SELECTION_ITEM_PATTERN_ID) if entry.raw_element is not None else None
        if sel_pat is not None and callable(getattr(sel_pat, "Select", None)):
            try:
                sel_pat.Select()
                self.perception.invalidate(entry.hwnd)
                return UIActionResult(
                    status=VerificationStatus.VERIFIED,
                    message=f"Selecionei '{entry.node.name or element_id}'.",
                    method="uia_pattern",
                    obtained_result="selected",
                )
            except Exception as exc:
                return UIActionResult(
                    status=VerificationStatus.FAILED,
                    message=f"Falha ao selecionar '{entry.node.name or element_id}': {exc}",
                    method="uia_pattern",
                )

        exp_pat = _try_get_pattern(entry.raw_element, UIA_EXPAND_COLLAPSE_PATTERN_ID) if entry.raw_element is not None else None
        if exp_pat is not None and callable(getattr(exp_pat, "Expand", None)):
            try:
                exp_pat.Expand()
                self.perception.invalidate(entry.hwnd)
                return UIActionResult(
                    status=VerificationStatus.VERIFIED,
                    message=f"Expandi '{entry.node.name or element_id}'.",
                    method="uia_pattern",
                    obtained_result="expanded",
                )
            except Exception as exc:
                return UIActionResult(
                    status=VerificationStatus.FAILED,
                    message=f"Falha ao expandir '{entry.node.name or element_id}': {exc}",
                    method="uia_pattern",
                )

        return UIActionResult(
            status=VerificationStatus.FAILED,
            message=f"O elemento '{entry.node.name or element_id}' não suporta seleção nem expansão nativa.",
            recoverable=True,
        )

    def set_text_field(
        self,
        element_id: str,
        value: str,
        *,
        window_id: str | None = None,
        scope: PermissionScope | None = None,
        autonomy_level: AutonomyLevel | None = None,
    ) -> UIActionResult:
        entry, error = self._validate_target(
            "set_text_field",
            element_id,
            window_id=window_id,
            scope=scope,
            autonomy_level=autonomy_level,
        )
        if error is not None or entry is None:
            return error or UIActionResult(status=VerificationStatus.FAILED, message="Alvo inválido.")

        val_pat = _try_get_pattern(entry.raw_element, UIA_VALUE_PATTERN_ID) if entry.raw_element is not None else None
        if val_pat is None or not callable(getattr(val_pat, "SetValue", None)):
            return UIActionResult(
                status=VerificationStatus.FAILED,
                message=f"O campo '{entry.node.name or element_id}' não suporta ValuePattern.SetValue.",
                recoverable=True,
                needs_intervention=True,
            )

        try:
            val_pat.SetValue(value)
        except Exception as exc:
            outcome = VerificationOutcome(
                status=VerificationStatus.INCONCLUSIVE,
                message=str(exc),
                method="uia",
                can_retry=False,
            )
            assert not should_auto_retry("insert", outcome)
            return UIActionResult(
                status=VerificationStatus.INCONCLUSIVE,
                message=f"Enviei o valor para '{entry.node.name or element_id}', mas ocorreu erro ao confirmar: {exc}",
                method="uia_pattern",
                recoverable=False,
                duplication_risk=True,
            )

        self.perception.invalidate(entry.hwnd)
        return UIActionResult(
            status=VerificationStatus.VERIFIED,
            message=f"Atualizei o campo '{entry.node.name or element_id}'.",
            method="uia_pattern",
            expected_result=value,
            obtained_result=value,
            duplication_risk=False,
        )

    def scroll(
        self,
        element_id: str | None = None,
        *,
        direction: Literal["up", "down", "left", "right"] = "down",
        amount: int = 3,
        window_id: str | None = None,
        scope: PermissionScope | None = None,
        autonomy_level: AutonomyLevel | None = None,
    ) -> UIActionResult:
        if element_id:
            entry, error = self._validate_target(
                "scroll",
                element_id,
                window_id=window_id,
                scope=scope,
                autonomy_level=autonomy_level,
            )
            if error is not None or entry is None:
                return error or UIActionResult(status=VerificationStatus.FAILED, message="Alvo inválido.")
            scroll_pat = _try_get_pattern(entry.raw_element, UIA_SCROLL_PATTERN_ID) if entry.raw_element is not None else None
            if scroll_pat is not None and callable(getattr(scroll_pat, "Scroll", None)):
                h = 0 if direction in {"up", "down"} else (1 if direction == "left" else 4)
                v = 0 if direction in {"left", "right"} else (1 if direction == "up" else 4)
                try:
                    scroll_pat.Scroll(h, v)
                    self.perception.invalidate(entry.hwnd)
                    return UIActionResult(
                        status=VerificationStatus.VERIFIED,
                        message=f"Rolei '{entry.node.name or element_id}' para {direction}.",
                        method="uia_pattern",
                    )
                except Exception as exc:
                    return UIActionResult(
                        status=VerificationStatus.INCONCLUSIVE,
                        message=f"Não consegui confirmar a rolagem: {exc}",
                        method="uia_pattern",
                    )

        if self._scroll_fn is not None:
            self._scroll_fn(0, 0, direction, max(1, min(10, int(amount))))
            return UIActionResult(
                status=VerificationStatus.SENT,
                message=f"Rolagem enviada para {direction}.",
                method="mouse",
            )
        return UIActionResult(
            status=VerificationStatus.INCONCLUSIVE,
            message="Nenhum elemento rolável ou backend de rolagem disponível.",
            recoverable=True,
        )

    # ── Sincronização (repete apenas observação, nunca ação) ──────────────────

    def wait_for_element(
        self,
        *,
        name: str | None = None,
        role: str | None = None,
        timeout_s: float = 3.0,
        poll_interval_s: float = 0.15,
    ) -> UIActionResult:
        deadline = self._clock() + max(0.05, float(timeout_s))
        attempts = 0
        while True:
            attempts += 1
            self.perception.observe(None, allow_ocr=False, allow_vision=False, force_refresh=True)
            matches = self.perception.sessions.find_elements(name=name, role=role, enabled_only=True)
            if matches:
                return UIActionResult(
                    status=VerificationStatus.VERIFIED,
                    message=f"Elemento disponível após {attempts} observação(ões).",
                    observed_evidence=f"attempts={attempts};matches={len(matches)}",
                    data={"elements": [el.node.to_compact_dict(el.element_id) for el in matches[:5]]},
                )
            if self._clock() >= deadline:
                return UIActionResult(
                    status=VerificationStatus.INCONCLUSIVE,
                    message="Tempo esgotado aguardando o elemento aparecer/habilitar.",
                    observed_evidence=f"attempts={attempts}",
                    recoverable=True,
                    needs_intervention=True,
                )
            if poll_interval_s > 0:
                self._sleep(poll_interval_s)

    def verify_result(
        self,
        *,
        expected_text: str | None = None,
        element_id: str | None = None,
    ) -> UIActionResult:
        obs = self.perception.observe(None, allow_ocr=False, allow_vision=False, force_refresh=True)
        if element_id:
            entry = self.perception.sessions.resolve(element_id)
            if entry is None:
                return UIActionResult(
                    status=VerificationStatus.INCONCLUSIVE,
                    message="Não consegui reencontrar o elemento para verificar.",
                )
            if expected_text is not None:
                val = entry.node.value or ""
                ok = expected_text.casefold() in val.casefold()
                return UIActionResult(
                    status=VerificationStatus.VERIFIED if ok else VerificationStatus.INCONCLUSIVE,
                    message="Resultado confirmado no elemento." if ok else "O valor esperado não apareceu no elemento.",
                    expected_result=expected_text,
                    obtained_result=val,
                )
            return UIActionResult(
                status=VerificationStatus.VERIFIED,
                message="Elemento presente na janela atual.",
                data={"element": entry.node.to_compact_dict(entry.element_id)},
            )
        if expected_text:
            focused = obs.window_snapshot.focused_element
            val = (focused.value_preview if focused and not focused.is_password else "") or ""
            if expected_text.casefold() in val.casefold():
                return UIActionResult(
                    status=VerificationStatus.VERIFIED,
                    message="Texto esperado confirmado no elemento focado.",
                    expected_result=expected_text,
                    obtained_result=val,
                )
        return UIActionResult(
            status=VerificationStatus.INCONCLUSIVE,
            message="Não foi possível confirmar o resultado esperado automaticamente.",
        )


__all__ = [
    "InteractionMethod",
    "UIActionResult",
    "UniversalUIActionService",
]
