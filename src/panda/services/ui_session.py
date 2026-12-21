"""Registro temporário em memória de janelas e elementos UIA com IDs seguros.

A IA recebe apenas identificadores temporários (`window_01`, `element_01`),
nunca handles reais do sistema operacional (`hwnd`) nem referências COM.
Qualquer mudança de foco, expiração ou escopo não autorizado invalida o acesso.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from panda.services.ui_automation import UIElementNode, UIWindowSnapshot

DEFAULT_SESSION_TTL_S = 15.0


def _norm_proc(name: str | None) -> str:
    return (name or "").strip().casefold().removesuffix(".exe")


@dataclass(frozen=True)
class UISessionElement:
    """Referência temporária vinculada a uma janela e a um `snapshot_id`."""

    element_id: str
    window_id: str
    snapshot_id: str
    hwnd: int
    process_name: str
    node: UIElementNode
    raw_element: Any = None


@dataclass(frozen=True)
class UISessionSnapshot:
    """Representação estruturada e compacta de uma janela observada."""

    window_id: str
    snapshot_id: str
    hwnd: int
    title: str
    process_name: str
    coverage: str
    has_modal_dialog: bool
    created_at: float
    elements: tuple[UISessionElement, ...] = ()
    notes: str | None = None

    def to_model_dict(self) -> dict[str, Any]:
        """Formato compacto para o modelo (sem `hwnd` ou referências internas)."""
        payload: dict[str, Any] = {
            "window": {
                "id": self.window_id,
                "title": self.title,
                "application": self.process_name,
                "coverage": self.coverage,
            },
            "elements": [el.node.to_compact_dict(el.element_id) for el in self.elements],
        }
        if self.has_modal_dialog:
            payload["window"]["has_modal_dialog"] = True
        if self.notes:
            payload["notes"] = self.notes
        return payload


class UISessionRegistry:
    """Gerencia snapshots temporários de UIA e invalida referências obsoletas."""

    def __init__(
        self,
        *,
        ttl_s: float = DEFAULT_SESSION_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_s = max(1.0, float(ttl_s))
        self._clock = clock
        self._window_counter = 0
        self._active: UISessionSnapshot | None = None
        self._elements_by_id: dict[str, UISessionElement] = {}

    @property
    def active_snapshot(self) -> UISessionSnapshot | None:
        if self._active is None:
            return None
        if self._clock() - self._active.created_at > self.ttl_s:
            self.invalidate()
            return None
        return self._active

    def store(
        self,
        snapshot: UIWindowSnapshot,
        elements: list[UIElementNode],
        raw_elements: list[Any] | None = None,
        *,
        allowed_processes: set[str] | frozenset[str] | None = None,
    ) -> UISessionSnapshot:
        """Registra um novo snapshot, invalidando IDs anteriores."""
        if allowed_processes is not None:
            allowed_norm = {_norm_proc(p) for p in allowed_processes if p}
            if allowed_norm and _norm_proc(snapshot.process_name) not in allowed_norm:
                raise PermissionError(
                    f"Janela '{snapshot.process_name or snapshot.title}' está fora do escopo autorizado."
                )

        self._window_counter += 1
        window_id = f"window_{self._window_counter:02d}"
        snapshot_id = uuid.uuid4().hex[:10]
        now = self._clock()
        raws = list(raw_elements) if raw_elements is not None else []

        session_elements: list[UISessionElement] = []
        mapping: dict[str, UISessionElement] = {}
        for idx, node in enumerate(elements, start=1):
            element_id = f"element_{idx:02d}"
            raw_obj = raws[idx - 1] if idx - 1 < len(raws) else None
            entry = UISessionElement(
                element_id=element_id,
                window_id=window_id,
                snapshot_id=snapshot_id,
                hwnd=snapshot.hwnd,
                process_name=snapshot.process_name,
                node=node,
                raw_element=raw_obj,
            )
            session_elements.append(entry)
            mapping[element_id] = entry

        session_snap = UISessionSnapshot(
            window_id=window_id,
            snapshot_id=snapshot_id,
            hwnd=snapshot.hwnd,
            title=snapshot.title,
            process_name=snapshot.process_name,
            coverage=snapshot.coverage,
            has_modal_dialog=snapshot.has_modal_dialog,
            created_at=now,
            elements=tuple(session_elements),
            notes=snapshot.notes,
        )
        self._active = session_snap
        self._elements_by_id = mapping
        return session_snap

    def resolve(
        self,
        element_id: str,
        *,
        window_id: str | None = None,
        current_hwnd: int | None = None,
        allowed_processes: set[str] | frozenset[str] | None = None,
    ) -> UISessionElement | None:
        """Valida e resolve um `element_id` temporário; retorna `None` se obsoleto ou inválido."""
        active = self.active_snapshot
        if active is None:
            return None
        if window_id is not None and active.window_id != window_id:
            return None
        if current_hwnd is not None and active.hwnd != current_hwnd:
            self.invalidate()
            return None
        entry = self._elements_by_id.get(element_id)
        if entry is None or entry.snapshot_id != active.snapshot_id:
            return None
        if allowed_processes is not None:
            allowed_norm = {_norm_proc(p) for p in allowed_processes if p}
            if allowed_norm and _norm_proc(entry.process_name) not in allowed_norm:
                return None
        return entry

    def find_elements(
        self,
        *,
        name: str | None = None,
        role: str | None = None,
        supported_action: str | None = None,
        enabled_only: bool = True,
    ) -> list[UISessionElement]:
        """Localiza elementos no snapshot ativo por nome parcial, papel ou ação suportada."""
        active = self.active_snapshot
        if active is None:
            return []
        name_q = (name or "").strip().casefold()
        role_q = (role or "").strip().casefold()
        action_q = (supported_action or "").strip().casefold()
        matches: list[UISessionElement] = []
        for entry in active.elements:
            node = entry.node
            if enabled_only and not node.enabled:
                continue
            if role_q and node.role.casefold() != role_q:
                continue
            if action_q and action_q not in {a.casefold() for a in node.supported_actions}:
                continue
            if name_q and name_q not in node.name.casefold() and name_q not in node.automation_id.casefold():
                continue
            matches.append(entry)
        return matches

    def invalidate(self, hwnd: int | None = None) -> None:
        """Invalida o snapshot atual (ou apenas se corresponder ao `hwnd` informado)."""
        if hwnd is not None and self._active is not None and self._active.hwnd != hwnd:
            return
        self._active = None
        self._elements_by_id.clear()


__all__ = [
    "DEFAULT_SESSION_TTL_S",
    "UISessionElement",
    "UISessionRegistry",
    "UISessionSnapshot",
]
