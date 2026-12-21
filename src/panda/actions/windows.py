"""Deterministic Windows window management and multi-monitor placement actions."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.services.app_discovery import COMMON_APP_ALIASES
from panda.services.window_manager import Win32WindowManager, WindowInfo
from panda.storage.repositories import normalize_text


class WindowTargetArgs(BaseModel):
    """Argumentos para ações sobre uma janela opcionalmente identificada por `app_name`."""

    model_config = ConfigDict(extra="forbid")
    app_name: str | None = Field(
        default=None,
        description="Nome/apelido do aplicativo ou título da janela. Se omitido, usa a janela ativa (excluindo o Panda).",
    )


class ListOpenWindowsArgs(BaseModel):
    """Argumentos para `list_open_windows`."""

    model_config = ConfigDict(extra="forbid")


class MoveWindowToMonitorArgs(BaseModel):
    """Argumentos para `move_window_to_monitor`."""

    model_config = ConfigDict(extra="forbid")
    monitor_index: int = Field(
        ...,
        ge=1,
        description="Índice 1-based do monitor de destino (ordenado da esquerda para direita).",
    )
    app_name: str | None = Field(
        default=None,
        description="Nome/apelido do aplicativo ou título da janela. Se omitido, usa a janela ativa (excluindo o Panda).",
    )


class SetPrimaryMonitorArgs(BaseModel):
    """Argumentos para `set_primary_monitor`."""

    model_config = ConfigDict(extra="forbid")
    monitor_index: int = Field(
        ...,
        ge=1,
        description="Número do monitor (1, 2, ...).",
    )


def _list_non_panda_windows(wm: Any, own_pid: int) -> list[WindowInfo]:
    try:
        windows = wm.list_windows(exclude_pid=own_pid)
    except TypeError:
        windows = wm.list_windows()
    return [w for w in windows if getattr(w, "pid", None) != own_pid]


def _build_search_tokens(app_name: str, deps: ActionDependencies) -> set[str]:
    norm = normalize_text(app_name)
    tokens: set[str] = {norm} if norm else set()
    if norm.endswith(".exe"):
        tokens.add(norm[:-4])

    registered = deps.apps_repo.get_by_name_or_alias(app_name)
    if registered is not None:
        tokens.add(normalize_text(registered.name))
        exe_stem = Path(registered.executable_path).stem
        exe_name = Path(registered.executable_path).name
        tokens.add(normalize_text(exe_stem))
        tokens.add(normalize_text(exe_name))
        for alias in registered.aliases:
            tokens.add(normalize_text(alias))

    for key, aliases in COMMON_APP_ALIASES.items():
        norm_aliases = {normalize_text(a) for a in aliases}
        if norm == key or norm in norm_aliases:
            tokens.add(key)
            tokens.update(norm_aliases)

    return {t for t in tokens if t}


def _find_matching_window(
    windows: list[WindowInfo],
    app_name: str,
    deps: ActionDependencies,
) -> WindowInfo | None:
    tokens = _build_search_tokens(app_name, deps)
    if not tokens:
        return None

    # 1. Correspondência exata em nome de processo/stem ou título
    for win in windows:
        proc_norm = normalize_text(win.process_name)
        proc_stem = normalize_text(Path(win.process_name).stem) if win.process_name else ""
        title_norm = normalize_text(win.title)
        if proc_norm in tokens or proc_stem in tokens or title_norm in tokens:
            return win

    # 2. Correspondência parcial (substring) em processo ou título
    for win in windows:
        proc_norm = normalize_text(win.process_name)
        proc_stem = normalize_text(Path(win.process_name).stem) if win.process_name else ""
        title_norm = normalize_text(win.title)
        if any(
            token in proc_norm or token in proc_stem or token in title_norm
            for token in tokens
        ):
            return win

    return None


def _resolve_target_window(
    wm: Any,
    deps: ActionDependencies,
    app_name: str | None,
    *,
    prefer_non_minimized: bool = False,
) -> WindowInfo | None:
    own_pid = os.getpid()
    windows = _list_non_panda_windows(wm, own_pid)
    if not windows:
        return None

    if app_name is not None and app_name.strip():
        return _find_matching_window(windows, app_name.strip(), deps)

    # app_name is None: excluir sempre o PID do Panda e escolher janela em primeiro plano ou topo da ordem Z
    fg_hwnd = wm.get_foreground_window()
    if fg_hwnd:
        for win in windows:
            if win.hwnd == fg_hwnd:
                return win

    if prefer_non_minimized:
        for win in windows:
            if not win.is_minimized:
                return win

    return windows[0]


def _verify(wm, target, sent, check, result):
    """Poll only the observation, never repeat an action."""
    if sent is False:
        return ActionResult(success=False, error_code="window_rejected",
                            message="O Windows recusou a operação na janela.")
    for delay in (0, 0.05, 0.12):
        if delay:
            time.sleep(delay)
        try:
            current = next((w for w in _list_non_panda_windows(wm, os.getpid())
                            if w.hwnd == target.hwnd and w.pid == target.pid), None)
            verified = check(current) if current else None
        except (RuntimeError, OSError):
            verified = None
        if verified:
            return result.model_copy(update={"verified": True})
    if verified is False:
        return ActionResult(success=False, error_code="window_state_mismatch",
                            message=f"A janela '{target.title}' não atingiu o estado solicitado.")
    return result.model_copy(update={"message": "Enviei o comando, mas não consegui verificar a janela."})


def register_windows_actions(
    registry: FunctionRegistry,
    deps: ActionDependencies,
) -> None:
    """Registra as ações determinísticas de gerenciamento de janelas e monitores."""

    def _get_wm() -> Any:
        if deps.window_manager is None:
            deps.window_manager = Win32WindowManager()
        return deps.window_manager

    def minimize_window(args: WindowTargetArgs) -> ActionResult:
        wm = _get_wm()
        target = _resolve_target_window(
            wm, deps, args.app_name, prefer_non_minimized=True
        )
        if target is None:
            msg = (
                f"Não encontrei uma janela aberta para '{args.app_name}'."
                if args.app_name
                else "Nenhuma janela de aplicativo disponível para minimizar."
            )
            return ActionResult(success=False, message=msg, error_code="window_not_found")

        sent = wm.minimize_window(target.hwnd)
        result = ActionResult(
            success=True,
            message=f"Janela '{target.title}' minimizada.",
            data={"hwnd": target.hwnd, "title": target.title, "process_name": target.process_name},
            context_updates={"last_app": target.process_name or target.title},
        )
        return _verify(wm, target, sent, lambda w: w.is_minimized, result)

    def maximize_window(args: WindowTargetArgs) -> ActionResult:
        wm = _get_wm()
        target = _resolve_target_window(wm, deps, args.app_name)
        if target is None:
            msg = (
                f"Não encontrei uma janela aberta para '{args.app_name}'."
                if args.app_name
                else "Nenhuma janela de aplicativo disponível para maximizar."
            )
            return ActionResult(success=False, message=msg, error_code="window_not_found")

        sent = wm.maximize_window(target.hwnd)
        result = ActionResult(
            success=True,
            message=f"Janela '{target.title}' maximizada.",
            data={"hwnd": target.hwnd, "title": target.title, "process_name": target.process_name},
            context_updates={"last_app": target.process_name or target.title},
        )
        return _verify(wm, target, sent, lambda w: w.is_maximized and not w.is_minimized, result)

    def restore_window(args: WindowTargetArgs) -> ActionResult:
        wm = _get_wm()
        target = _resolve_target_window(wm, deps, args.app_name)
        if target is None:
            msg = (
                f"Não encontrei uma janela aberta para '{args.app_name}'."
                if args.app_name
                else "Nenhuma janela de aplicativo disponível para restaurar."
            )
            return ActionResult(success=False, message=msg, error_code="window_not_found")

        sent = wm.restore_window(target.hwnd)
        result = ActionResult(
            success=True,
            message=f"Janela '{target.title}' restaurada.",
            data={"hwnd": target.hwnd, "title": target.title, "process_name": target.process_name},
            context_updates={"last_app": target.process_name or target.title},
        )
        return _verify(wm, target, sent, lambda w: not w.is_minimized and not w.is_maximized, result)

    def focus_window(args: WindowTargetArgs) -> ActionResult:
        wm = _get_wm()
        own_pid = os.getpid()
        windows = _list_non_panda_windows(wm, own_pid)
        if not windows:
            return ActionResult(
                success=False,
                message="Não há outras janelas visíveis para alternar o foco.",
                error_code="window_not_found",
            )

        if args.app_name is not None and args.app_name.strip():
            target = _find_matching_window(windows, args.app_name.strip(), deps)
            if target is None:
                return ActionResult(
                    success=False,
                    message=f"Não encontrei uma janela aberta para '{args.app_name}'.",
                    error_code="window_not_found",
                )
        else:
            # Alterna para a próxima janela visível de nível superior (não-Panda) em ordem Z
            fg_hwnd = wm.get_foreground_window()
            target = windows[0]
            if fg_hwnd:
                for idx, win in enumerate(windows):
                    if win.hwnd == fg_hwnd:
                        if len(windows) > 1:
                            target = windows[(idx + 1) % len(windows)]
                        else:
                            target = win
                        break

        sent = wm.focus_window(target.hwnd)
        result = ActionResult(
            success=True,
            message=f"Foco alterado para '{target.title}'.",
            data={"hwnd": target.hwnd, "title": target.title, "process_name": target.process_name},
            context_updates={"last_app": target.process_name or target.title},
        )
        return _verify(wm, target, sent, lambda w: wm.get_foreground_window() == w.hwnd, result)

    def list_open_windows(_args: ListOpenWindowsArgs) -> ActionResult:
        wm = _get_wm()
        own_pid = os.getpid()
        windows = _list_non_panda_windows(wm, own_pid)
        monitors = wm.list_monitors()

        serialized_windows = [
            {
                "hwnd": w.hwnd,
                "title": w.title,
                "pid": w.pid,
                "process_name": w.process_name,
                "is_minimized": w.is_minimized,
                "is_maximized": w.is_maximized,
                "rect": list(w.rect),
            }
            for w in windows
        ]
        serialized_monitors = [
            {
                "index": m.index,
                "left": m.left,
                "top": m.top,
                "right": m.right,
                "bottom": m.bottom,
                "is_primary": m.is_primary,
                "device_name": m.device_name,
            }
            for m in monitors
        ]

        if not windows:
            return ActionResult(
                success=True,
                message="Nenhuma janela aberta de outro aplicativo encontrada.",
                data={"windows": [], "monitors": serialized_monitors, "count": 0},
            )

        preview = ", ".join(w.title for w in windows[:6])
        suffix = f" (e mais {len(windows) - 6})" if len(windows) > 6 else ""
        return ActionResult(
            success=True,
            message=f"Há {len(windows)} janela(s) aberta(s): {preview}{suffix}.",
            data={
                "windows": serialized_windows,
                "monitors": serialized_monitors,
                "count": len(windows),
            },
        )

    def move_window_to_monitor(args: MoveWindowToMonitorArgs) -> ActionResult:
        wm = _get_wm()
        target = _resolve_target_window(wm, deps, args.app_name)
        if target is None:
            msg = (
                f"Não encontrei uma janela aberta para '{args.app_name}'."
                if args.app_name
                else "Nenhuma janela de aplicativo disponível para mover."
            )
            return ActionResult(success=False, message=msg, error_code="window_not_found")

        try:
            monitor = wm.move_window_to_monitor(target.hwnd, args.monitor_index)
        except ValueError as exc:
            return ActionResult(
                success=False,
                message=str(exc),
                error_code="invalid_monitor",
            )
        except RuntimeError as exc:
            return ActionResult(
                success=False,
                message=str(exc),
                error_code="monitor_error",
            )

        sent = True

        def on_monitor(w):
            if w.is_minimized:
                return None
            left, top, right, bottom = w.rect
            return (monitor.left <= (left + right) / 2 < monitor.right
                    and monitor.top <= (top + bottom) / 2 < monitor.bottom)

        result = ActionResult(
            success=True,
            message=f"Janela '{target.title}' movida para o monitor {monitor.index}.",
            data={
                "hwnd": target.hwnd,
                "title": target.title,
                "process_name": target.process_name,
                "monitor_index": monitor.index,
            },
            context_updates={"last_app": target.process_name or target.title},
        )
        return _verify(wm, target, sent, lambda w: on_monitor(w), result)

    registry.register(
        name="minimize_window",
        description="Minimiza a janela do aplicativo especificado ou a janela ativa atual.",
        args_model=WindowTargetArgs,
        handler=minimize_window,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="windows",
    )

    registry.register(
        name="maximize_window",
        description="Maximiza a janela do aplicativo especificado ou a janela ativa atual.",
        args_model=WindowTargetArgs,
        handler=maximize_window,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="windows",
    )

    registry.register(
        name="restore_window",
        description="Restaura uma janela minimizada ou maximizada para o tamanho normal.",
        args_model=WindowTargetArgs,
        handler=restore_window,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="windows",
    )

    registry.register(
        name="focus_window",
        description="Traz a janela do aplicativo especificado para frente, ou alterna para a próxima janela aberta em ordem Z se omitido.",
        args_model=WindowTargetArgs,
        handler=focus_window,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="windows",
    )

    registry.register(
        name="list_open_windows",
        description="Lista as janelas abertas e os monitores detectados no sistema.",
        args_model=ListOpenWindowsArgs,
        handler=list_open_windows,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="windows",
    )

    def set_primary_monitor(args: SetPrimaryMonitorArgs) -> ActionResult:
        try:
            wm = deps.window_manager or Win32WindowManager()
            ok, msg = wm.set_primary_monitor(args.monitor_index)
        except Exception as exc:
            return ActionResult(
                success=False,
                message=f"Não foi possível trocar o monitor principal: {exc}",
                error_code="set_primary_monitor_failed",
            )
        if not ok:
            return ActionResult(
                success=False,
                message=msg,
                error_code="set_primary_monitor_failed",
            )
        return ActionResult(
            success=True,
            message=msg,
            data={"monitor_index": args.monitor_index},
            context_updates={"last_monitor_index": args.monitor_index},
        )

    registry.register(
        name="move_window_to_monitor",
        description="Move uma janela para outro monitor (índice 1-based), preservando o estado maximizado quando aplicável.",
        args_model=MoveWindowToMonitorArgs,
        handler=move_window_to_monitor,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="windows",
    )

    registry.register(
        name="set_primary_monitor",
        description="Define qual monitor (índice 1-based) será o monitor principal do Windows.",
        args_model=SetPrimaryMonitorArgs,
        handler=set_primary_monitor,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=True,
        category="windows",
    )
