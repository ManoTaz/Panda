"""Deterministic Windows application actions (open, close, register, list)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

import psutil
from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.registry.security import (
    is_blocked_shell_interpreter,
    is_protected_system_process,
    validate_executable_path,
)
from panda.services.app_discovery import COMMON_APP_ALIASES, AppDiscoveryService
from panda.storage.models import RegisteredApp
from panda.storage.repositories import normalize_text

WM_CLOSE = 0x0010
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class OpenAppArgs(BaseModel):
    """Argumentos para `open_app`."""

    model_config = ConfigDict(extra="forbid")
    app_name: str = Field(..., min_length=1, description="Nome ou apelido do aplicativo a abrir.")


class CloseAppArgs(BaseModel):
    """Argumentos para `close_app`."""

    model_config = ConfigDict(extra="forbid")
    app_name: str = Field(..., min_length=1, description="Nome ou apelido do aplicativo a fechar.")
    force: bool = Field(
        default=False,
        description="Se True, encerra o processo à força (terminate/kill). Padrão False envia WM_CLOSE.",
    )


class RegisterAppArgs(BaseModel):
    """Argumentos para `register_app`."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, description="Nome amigável do aplicativo.")
    executable_path: str = Field(..., min_length=1, description="Caminho para o .exe ou .lnk.")
    aliases: list[str] = Field(default_factory=list, description="Apelidos alternativos.")


class ListInstalledAppsArgs(BaseModel):
    """Argumentos para `list_installed_apps`."""

    model_config = ConfigDict(extra="forbid")
    query: str | None = Field(
        default=None,
        description="Filtro opcional por nome, apelido ou executável.",
    )


def _configure_wm_close_prototypes(user32: Any) -> None:
    """Configura `argtypes` e `restype` explícitos para handles 64-bit em `_default_send_wm_close`."""
    sigs: dict[str, tuple[list[Any], Any]] = {
        "IsWindowVisible": ([wintypes.HWND], wintypes.BOOL),
        "GetWindowThreadProcessId": (
            [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)],
            wintypes.DWORD,
        ),
        "PostMessageW": (
            [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
            wintypes.BOOL,
        ),
        "EnumWindows": ([_WNDENUMPROC, wintypes.LPARAM], wintypes.BOOL),
    }
    for name, (argtypes, restype) in sigs.items():
        fn = getattr(user32, name, None)
        if fn is not None:
            fn.argtypes = argtypes
            fn.restype = restype


def _default_send_wm_close(pids: set[int]) -> int:
    """Envia WM_CLOSE para todas as janelas visíveis pertencentes aos `pids` informados."""
    if os.name != "nt" or not pids:
        return 0
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return 0
    user32 = windll.user32
    _configure_wm_close_prototypes(user32)

    closed_windows = 0

    def callback(hwnd: int, _lparam: int) -> bool:
        nonlocal closed_windows
        if not user32.IsWindowVisible(hwnd):
            return True
        pid_val = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        if int(pid_val.value) in pids:
            if user32.PostMessageW(hwnd, WM_CLOSE, 0, 0):
                closed_windows += 1
        return True

    cb = _WNDENUMPROC(callback)
    user32.EnumWindows(cb, 0)
    return closed_windows


def _find_app_in_repo(apps_repo: Any, app_name: str) -> RegisteredApp | None:
    matched = apps_repo.get_by_name_or_alias(app_name)
    if matched is not None:
        return matched

    norm_query = normalize_text(app_name)
    if not norm_query:
        return None
    for app in apps_repo.list_all():
        if norm_query in normalize_text(app.name):
            return app
        if any(norm_query in normalize_text(alias) for alias in app.aliases):
            return app
    return None


_GENERIC_APP_TOKENS: frozenset[str] = frozenset(
    {"app", "browser", "navegador", "programa", "microsoft", "windows", "desktop", "the"}
)


def _candidate_process_names(app_name: str, registered: RegisteredApp | None) -> set[str]:
    names: set[str] = set()
    norm_query = normalize_text(app_name)
    if norm_query:
        names.add(norm_query)
        names.add(norm_query.removesuffix(".exe"))
        compact = norm_query.replace(" ", "")
        if compact:
            names.add(compact)
        parts = [p for p in norm_query.removesuffix(".exe").split() if len(p) >= 3]
        if len(parts) > 1:
            for part in parts:
                if part not in _GENERIC_APP_TOKENS:
                    names.add(part)

    if registered is not None:
        exe_name = Path(registered.executable_path).name.casefold()
        exe_stem = Path(registered.executable_path).stem.casefold()
        names.add(exe_name)
        names.add(exe_stem)
        names.add(normalize_text(registered.name))
        for alias in registered.aliases:
            norm_alias = normalize_text(alias)
            if norm_alias:
                names.add(norm_alias)

    for key, aliases in COMMON_APP_ALIASES.items():
        norm_aliases = {normalize_text(a) for a in aliases}
        if norm_query == key or norm_query in norm_aliases:
            names.add(key)
            names.update(norm_aliases)

    return {n for n in names if n}


def register_apps_actions(
    registry: FunctionRegistry,
    deps: ActionDependencies,
    *,
    discovery_service: AppDiscoveryService | None = None,
    window_closer: Callable[[set[int]], int] | None = None,
) -> None:
    """Registra as ações determinísticas de aplicativos no `FunctionRegistry`."""
    discovery = (
        discovery_service
        or getattr(deps, "app_discovery", None)
        or AppDiscoveryService()
    )
    send_wm_close = window_closer or _default_send_wm_close

    def open_app(args: OpenAppArgs) -> ActionResult:
        query = args.app_name.strip()
        if is_blocked_shell_interpreter(query):
            return ActionResult(
                success=False,
                message=f"Por segurança, o interpretador '{query}' não pode ser aberto.",
                error_code="blocked_shell_interpreter",
            )

        registered = _find_app_in_repo(deps.apps_repo, query)
        launch_args: list[str] = []
        resolved_name = query
        exe_path_str = ""

        if registered is not None:
            resolved_name = registered.name
            exe_path_str = registered.executable_path
            launch_args = list(registered.launch_args)
        else:
            discovered = discovery.resolve_from_system(query)
            if discovered is not None:
                resolved_name = discovered.name
                exe_path_str = discovered.executable_path
                launch_args = list(discovered.launch_args)
            else:
                which_hit = shutil.which(query) or shutil.which(f"{query}.exe")
                if (
                    which_hit
                    and Path(which_hit).suffix.lower() in {".exe", ".lnk"}
                    and not is_blocked_shell_interpreter(which_hit)
                ):
                    resolved_name = Path(which_hit).stem
                    exe_path_str = which_hit

        if not exe_path_str:
            return ActionResult(
                success=False,
                message=f"Não encontrei o aplicativo '{query}'. Você pode cadastrá-lo na aba de Aplicativos.",
                error_code="app_not_found",
            )

        if is_blocked_shell_interpreter(exe_path_str):
            return ActionResult(
                success=False,
                message=f"Por segurança, o executável '{exe_path_str}' é bloqueado.",
                error_code="blocked_shell_interpreter",
            )

        target_path = Path(os.path.expandvars(exe_path_str)).expanduser()
        try:
            target_exists = target_path.exists()
        except OSError:
            target_exists = False
        if not target_exists:
            which_fallback = shutil.which(exe_path_str)
            if (
                which_fallback
                and Path(which_fallback).suffix.lower() in {".exe", ".lnk"}
                and not is_blocked_shell_interpreter(which_fallback)
            ):
                target_path = Path(which_fallback)
            else:
                return ActionResult(
                    success=False,
                    message=f"O executável de '{resolved_name}' não foi encontrado em '{exe_path_str}'.",
                    error_code="executable_not_found",
                )

        # Se já houver janela aberta correspondente, traz para o foco sem abrir nova instância.
        wm = getattr(deps, "window_manager", None)
        if wm is not None:
            try:
                from panda.actions.windows import _find_matching_window

                open_windows = wm.list_windows(exclude_pid=os.getpid())
                existing = _find_matching_window(open_windows, resolved_name, deps) or (
                    _find_matching_window(open_windows, query, deps)
                    if query.casefold() != resolved_name.casefold()
                    else None
                )
                if existing is not None and wm.focus_window(existing.hwnd):
                    return ActionResult(
                        success=True,
                        verified=True,
                        message=f"'{resolved_name}' já estava aberto — trouxe para o foco.",
                        data={
                            "app_name": resolved_name,
                            "hwnd": existing.hwnd,
                            "already_open": True,
                            "executable_path": str(target_path),
                        },
                        context_updates={"last_app": resolved_name},
                    )
            except Exception:
                pass

        process = None
        try:
            if target_path.suffix.lower() == ".lnk":
                os.startfile(str(target_path))  # noqa: S606
            else:
                process = subprocess.Popen([str(target_path), *launch_args], shell=False)
        except OSError as exc:
            return ActionResult(
                success=False,
                message=f"Falha ao abrir '{resolved_name}': {exc}",
                error_code="launch_failed",
            )

        # Launchers may exit successfully after handing off to another process.
        poll = getattr(process, "poll", None)
        code = poll() if callable(poll) else None
        if isinstance(code, int) and code != 0:
            return ActionResult(success=False, error_code="launch_failed",
                                message=f"{resolved_name} saiu com código {code}.")
        return ActionResult(
            success=True,
            message=f"Solicitei a abertura de {resolved_name}.",
            data={
                "app_name": resolved_name,
                "executable_path": str(target_path),
                "launch_args": launch_args,
            },
            context_updates={"last_app": resolved_name},
        )

    def close_app(args: CloseAppArgs) -> ActionResult:
        query = args.app_name.strip()
        if is_protected_system_process(query):
            return ActionResult(
                success=False,
                message=f"'{query}' é um processo crítico do sistema e não pode ser encerrado.",
                error_code="protected_process",
            )

        registered = _find_app_in_repo(deps.apps_repo, query)
        if registered is not None and is_protected_system_process(
            Path(registered.executable_path).name
        ):
            return ActionResult(
                success=False,
                message=f"'{registered.name}' é um processo crítico do sistema e não pode ser encerrado.",
                error_code="protected_process",
            )

        display_name = registered.name if registered is not None else query
        candidates = _candidate_process_names(query, registered)

        if normalize_text(query) in {"navegador", "browser"}:
            default_browser = str(
                deps.settings_repo.get_preferences().get("default_browser") or ""
            ).strip()
            if default_browser and normalize_text(default_browser) not in {
                "system",
                "default",
                "sistema",
                "padrao",
            }:
                browser_reg = _find_app_in_repo(deps.apps_repo, default_browser)
                candidates.update(_candidate_process_names(default_browser, browser_reg))

        if registered is None:
            discovered_match = discovery.resolve_from_system(query)
            if discovered_match is not None:
                candidates.add(Path(discovered_match.executable_path).name.casefold())
                candidates.add(Path(discovered_match.executable_path).stem.casefold())

        own_pid = os.getpid()

        matched_procs: list[psutil.Process] = []
        for proc in psutil.process_iter(["pid", "name", "exe"]):
            try:
                pid = int(proc.info["pid"])
                if pid == own_pid:
                    continue
                proc_name = str(proc.info.get("name") or "").strip()
                proc_stem = Path(proc_name).stem.casefold() if proc_name else ""
                exe_stem = (
                    Path(str(proc.info.get("exe") or "")).stem.casefold()
                    if proc.info.get("exe")
                    else ""
                )
                norm_proc = normalize_text(proc_name)
                if (
                    norm_proc in candidates
                    or proc_name.casefold() in candidates
                    or proc_stem in candidates
                    or (exe_stem and exe_stem in candidates)
                ):
                    if is_protected_system_process(pid) or is_protected_system_process(proc_name):
                        return ActionResult(
                            success=False,
                            message=f"O processo '{proc_name}' é protegido pelo sistema e não pode ser encerrado.",
                            error_code="protected_process",
                        )
                    matched_procs.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if not matched_procs:
            return ActionResult(
                success=False,
                message=f"Não encontrei nenhum processo em execução para '{display_name}'.",
                error_code="process_not_running",
            )

        matched_pids = {p.pid for p in matched_procs}
        effective_safety = (
            SafetyLevel.DESTRUCTIVE.value if args.force else SafetyLevel.MODERATE.value
        )

        if not args.force:
            closed_windows = send_wm_close(matched_pids)
            if closed_windows > 0:
                _, remaining_procs = psutil.wait_procs(matched_procs, timeout=1.2)
                if not remaining_procs:
                    return ActionResult(
                        success=True,
                        verified=True,
                        message=f"Fechei {display_name}.",
                        data={
                            "app_name": display_name,
                            "force": False,
                            "safety_level": effective_safety,
                            "closed_windows": closed_windows,
                            "pids": sorted(matched_pids),
                        },
                        context_updates={"last_app": display_name},
                    )
            return ActionResult(
                success=False,
                error_code="app_still_running",
                message=f"{display_name} continua em execução. Confira se há alterações para salvar.",
            )

        # force=True (somente após confirmação no ConfirmationGate)
        terminated_pids: list[int] = []
        killed_pids: list[int] = []
        alive_after_term: list[psutil.Process] = []
        for proc in matched_procs:
            try:
                proc.terminate()
                terminated_pids.append(proc.pid)
                alive_after_term.append(proc)
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied as exc:
                return ActionResult(
                    success=False,
                    message=f"Permissão negada ao encerrar '{display_name}': {exc}",
                    error_code="access_denied",
                )

        _, still_alive = psutil.wait_procs(alive_after_term, timeout=1.5)
        for proc in still_alive:
            try:
                proc.kill()
                killed_pids.append(proc.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if still_alive:
            _, survivors = psutil.wait_procs(still_alive, timeout=0.8)
            if survivors:
                return ActionResult(success=False, error_code="app_still_running",
                                    message=f"{display_name} ainda está em execução.")
        return ActionResult(
            success=True,
            verified=True,
            message=f"Encerrei o aplicativo {display_name} à força.",
            data={
                "app_name": display_name,
                "force": True,
                "safety_level": effective_safety,
                "terminated_pids": terminated_pids,
                "killed_pids": killed_pids,
            },
            context_updates={"last_app": display_name},
        )

    def register_app(args: RegisterAppArgs) -> ActionResult:
        clean_name = " ".join(args.name.split()).strip()
        if is_blocked_shell_interpreter(clean_name):
            return ActionResult(
                success=False,
                message=f"Não é permitido cadastrar o interpretador de shell '{clean_name}'.",
                error_code="blocked_shell_interpreter",
            )

        try:
            validated_exe = validate_executable_path(args.executable_path)
        except (ValueError, FileNotFoundError) as exc:
            return ActionResult(
                success=False,
                message=f"Caminho de executável inválido: {exc}",
                error_code="invalid_executable_path",
            )

        saved = deps.apps_repo.add_or_update(
            RegisteredApp(
                name=clean_name,
                executable_path=str(validated_exe),
                aliases=list(args.aliases),
                source="manual",
            )
        )
        return ActionResult(
            success=True,
            message=f"Aplicativo '{saved.name}' cadastrado com sucesso.",
            data={"app": saved.model_dump()},
            context_updates={"last_app": saved.name},
        )

    def list_installed_apps(args: ListInstalledAppsArgs) -> ActionResult:
        apps = deps.apps_repo.list_all()
        if not apps:
            try:
                apps = discovery.sync_to_repo(deps.apps_repo)
            except Exception:
                apps = []

        if args.query:
            norm_q = normalize_text(args.query)
            filtered = [
                app
                for app in apps
                if norm_q in normalize_text(app.name)
                or any(norm_q in normalize_text(a) for a in app.aliases)
                or norm_q in normalize_text(Path(app.executable_path).stem)
            ]
        else:
            filtered = apps

        if not filtered:
            msg = (
                f"Nenhum aplicativo encontrado para '{args.query}'."
                if args.query
                else "Nenhum aplicativo cadastrado ou descoberto até o momento."
            )
            return ActionResult(
                success=True,
                message=msg,
                data={"apps": [], "count": 0},
            )

        preview_names = ", ".join(app.name for app in filtered[:10])
        suffix = f" (e mais {len(filtered) - 10})" if len(filtered) > 10 else ""
        return ActionResult(
            success=True,
            message=f"Encontrei {len(filtered)} aplicativo(s): {preview_names}{suffix}.",
            data={
                "apps": [app.model_dump() for app in filtered],
                "count": len(filtered),
            },
        )

    registry.register(
        name="open_app",
        description="Abre um aplicativo cadastrado, descoberto no Windows ou disponível no PATH por nome ou apelido.",
        args_model=OpenAppArgs,
        handler=open_app,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="apps",
    )

    registry.register(
        name="close_app",
        description="Solicita o fechamento normal do aplicativo. Use force apenas se o usuário pedir explicitamente.",
        args_model=CloseAppArgs,
        handler=close_app,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=True,
        category="apps",
    )

    registry.register(
        name="register_app",
        description="Cadastra um aplicativo local (.exe ou .lnk) com apelidos opcionais.",
        args_model=RegisterAppArgs,
        handler=register_app,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="apps",
    )

    registry.register(
        name="list_installed_apps",
        description="Lista ou pesquisa aplicativos cadastrados e descobertos no computador.",
        args_model=ListInstalledAppsArgs,
        handler=list_installed_apps,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="apps",
    )
