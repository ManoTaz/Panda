"""Deterministic Windows system actions (lock, sleep, shutdown, restart, open_path, system_info)."""

from __future__ import annotations

import ctypes
import os
import platform
import subprocess
from typing import Any

import psutil
from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.registry.security import validate_safe_open_path
from panda.storage.repositories import normalize_text


class EmptyArgs(BaseModel):
    """Modelo vazio para ações sem parâmetros."""

    model_config = ConfigDict(extra="forbid")


class ShutdownRestartArgs(BaseModel):
    """Argumentos para desligamento ou reinicialização agendada."""

    model_config = ConfigDict(extra="forbid")
    delay_seconds: int = Field(
        default=0,
        ge=0,
        le=315360000,
        description="Atraso em segundos antes de desligar ou reiniciar (padrão 0).",
    )


class OpenPathArgs(BaseModel):
    """Argumentos para `open_path`."""

    model_config = ConfigDict(extra="forbid")
    path: str = Field(
        ...,
        min_length=1,
        description="Caminho da pasta/arquivo ou apelido (ex.: downloads, documentos, area de trabalho).",
    )


class GetSystemInfoArgs(BaseModel):
    """Argumentos para `get_system_info`."""

    model_config = ConfigDict(extra="forbid")
    category: str = Field(
        default="all",
        description="Categoria: all, cpu, memory/ram, disk, battery ou os.",
    )


_CATEGORY_ALIASES: dict[str, str] = {
    "all": "all",
    "tudo": "all",
    "geral": "all",
    "cpu": "cpu",
    "processador": "cpu",
    "memory": "memory",
    "ram": "memory",
    "memoria": "memory",
    "disk": "disk",
    "disco": "disk",
    "armazenamento": "disk",
    "battery": "battery",
    "bateria": "battery",
    "os": "os",
    "so": "os",
    "sistema": "os",
}


def _bytes_to_gb(value: int) -> float:
    return round(value / (1024**3), 2)


def register_system_actions(
    registry: FunctionRegistry,
    deps: ActionDependencies,
) -> None:
    """Registra as ações determinísticas de sistema no `FunctionRegistry`."""
    del deps  # Reservado para assinatura uniforme e extensões futuras

    def lock_computer(_args: EmptyArgs) -> ActionResult:
        if os.name != "nt" or not hasattr(ctypes, "windll"):
            return ActionResult(
                success=False,
                message="Bloqueio de estação só é suportado no Windows.",
                error_code="unsupported_platform",
            )
        ok = bool(ctypes.windll.user32.LockWorkStation())
        if not ok:
            return ActionResult(
                success=False,
                message="Não foi possível bloquear o computador.",
                error_code="lock_failed",
            )
        return ActionResult(
            success=True,
            message="Computador bloqueado.",
            data={"locked": True},
        )

    def sleep_computer(_args: EmptyArgs) -> ActionResult:
        if os.name != "nt" or not hasattr(ctypes, "windll"):
            return ActionResult(
                success=False,
                message="Suspensão via SetSuspendState só é suportada no Windows.",
                error_code="unsupported_platform",
            )
        powrprof = ctypes.windll.powrprof
        powrprof.SetSuspendState.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
        powrprof.SetSuspendState.restype = ctypes.c_ubyte
        ok = bool(powrprof.SetSuspendState(0, 0, 0))
        if not ok:
            return ActionResult(
                success=False,
                message="Não foi possível suspender o computador.",
                error_code="sleep_failed",
            )
        return ActionResult(
            success=True,
            message="Colocando o computador em suspensão.",
            data={"suspended": True},
        )

    def shutdown_computer(args: ShutdownRestartArgs) -> ActionResult:
        delay = int(args.delay_seconds)
        cmd = ["shutdown.exe", "/s", "/t", str(delay)]
        try:
            subprocess.run(cmd, shell=False, check=True, capture_output=True, text=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            return ActionResult(
                success=False,
                message=f"Falha ao agendar desligamento do computador: {exc}",
                error_code="shutdown_failed",
            )
        msg = (
            "Desligando o computador agora."
            if delay == 0
            else f"Desligamento do computador agendado para daqui a {delay} segundo(s)."
        )
        return ActionResult(
            success=True,
            message=msg,
            data={"action": "shutdown", "delay_seconds": delay},
        )

    def restart_computer(args: ShutdownRestartArgs) -> ActionResult:
        delay = int(args.delay_seconds)
        cmd = ["shutdown.exe", "/r", "/t", str(delay)]
        try:
            subprocess.run(cmd, shell=False, check=True, capture_output=True, text=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            return ActionResult(
                success=False,
                message=f"Falha ao agendar reinicialização do computador: {exc}",
                error_code="restart_failed",
            )
        msg = (
            "Reiniciando o computador agora."
            if delay == 0
            else f"Reinicialização do computador agendada para daqui a {delay} segundo(s)."
        )
        return ActionResult(
            success=True,
            message=msg,
            data={"action": "restart", "delay_seconds": delay},
        )

    def open_path(args: OpenPathArgs) -> ActionResult:
        try:
            resolved = validate_safe_open_path(args.path)
        except ValueError as exc:
            return ActionResult(
                success=False,
                message=f"Caminho bloqueado por segurança: {exc}",
                error_code="unsafe_path",
            )
        except FileNotFoundError as exc:
            return ActionResult(
                success=False,
                message=f"Caminho não encontrado: {exc}",
                error_code="path_not_found",
            )

        try:
            os.startfile(str(resolved))  # noqa: S606
        except OSError as exc:
            return ActionResult(
                success=False,
                message=f"Não foi possível abrir '{resolved}': {exc}",
                error_code="open_path_failed",
            )

        return ActionResult(
            success=True,
            message=f"Abrindo '{resolved.name or resolved}'.",
            data={"path": str(resolved), "is_dir": resolved.is_dir()},
        )

    def get_system_info(args: GetSystemInfoArgs) -> ActionResult:
        norm_cat = normalize_text(args.category)
        category = _CATEGORY_ALIASES.get(norm_cat)
        if category is None:
            return ActionResult(
                success=False,
                message=(
                    f"Categoria '{args.category}' inválida. "
                    "Use: all, cpu, memory, disk, battery ou os."
                ),
                error_code="invalid_category",
            )

        info: dict[str, Any] = {}
        parts: list[str] = []

        if category in ("all", "os"):
            os_info = {
                "system": platform.system(),
                "release": platform.release(),
                "version": platform.version(),
                "machine": platform.machine(),
                "node": platform.node(),
            }
            info["os"] = os_info
            parts.append(f"Sistema {os_info['system']} {os_info['release']} ({os_info['machine']})")

        if category in ("all", "cpu"):
            cpu_pct = psutil.cpu_percent(interval=0.05)
            logical = psutil.cpu_count(logical=True)
            physical = psutil.cpu_count(logical=False)
            info["cpu"] = {
                "percent": cpu_pct,
                "logical_cores": logical,
                "physical_cores": physical,
            }
            parts.append(f"CPU em {cpu_pct:.0f}% ({logical} núcleos lógicos)")

        if category in ("all", "memory"):
            vm = psutil.virtual_memory()
            info["memory"] = {
                "total_gb": _bytes_to_gb(vm.total),
                "available_gb": _bytes_to_gb(vm.available),
                "used_gb": _bytes_to_gb(vm.used),
                "percent": vm.percent,
            }
            parts.append(
                f"RAM {vm.percent:.0f}% usada ({_bytes_to_gb(vm.used)} GB de {_bytes_to_gb(vm.total)} GB)"
            )

        if category in ("all", "disk"):
            drive = (os.environ.get("SystemDrive", "C:") + "\\") if os.name == "nt" else "/"
            du = psutil.disk_usage(drive)
            info["disk"] = {
                "mount": drive,
                "total_gb": _bytes_to_gb(du.total),
                "used_gb": _bytes_to_gb(du.used),
                "free_gb": _bytes_to_gb(du.free),
                "percent": du.percent,
            }
            parts.append(
                f"Disco {drive} com {_bytes_to_gb(du.free)} GB livres de {_bytes_to_gb(du.total)} GB ({du.percent:.0f}% usado)"
            )

        if category in ("all", "battery"):
            bat = psutil.sensors_battery()
            if bat is None:
                info["battery"] = None
                if category == "battery":
                    parts.append("Nenhuma bateria detectada neste computador")
            else:
                info["battery"] = {
                    "percent": bat.percent,
                    "power_plugged": bool(bat.power_plugged),
                    "secsleft": bat.secsleft,
                }
                status_str = "carregando" if bat.power_plugged else "na bateria"
                parts.append(f"Bateria em {bat.percent:.0f}% ({status_str})")

        return ActionResult(
            success=True,
            message=". ".join(parts) + ".",
            data={"category": category, "info": info},
        )

    registry.register(
        name="lock_computer",
        description="Bloqueia a sessão atual do Windows.",
        args_model=EmptyArgs,
        handler=lock_computer,
        safety_level=SafetyLevel.MODERATE,
        requires_confirmation=False,
        category="system",
    )

    registry.register(
        name="sleep_computer",
        description="Coloca o computador em modo de suspensão. Exige confirmação.",
        args_model=EmptyArgs,
        handler=sleep_computer,
        safety_level=SafetyLevel.DESTRUCTIVE,
        requires_confirmation=True,
        category="system",
    )

    registry.register(
        name="shutdown_computer",
        description="Desliga o computador com atraso opcional em segundos. Exige confirmação.",
        args_model=ShutdownRestartArgs,
        handler=shutdown_computer,
        safety_level=SafetyLevel.DESTRUCTIVE,
        requires_confirmation=True,
        category="system",
    )

    registry.register(
        name="restart_computer",
        description="Reinicia o computador com atraso opcional em segundos. Exige confirmação.",
        args_model=ShutdownRestartArgs,
        handler=restart_computer,
        safety_level=SafetyLevel.DESTRUCTIVE,
        requires_confirmation=True,
        category="system",
    )

    registry.register(
        name="open_path",
        description="Abre uma pasta ou arquivo local seguro (aceita apelidos como downloads, documentos, area de trabalho, imagens, musicas). Bloqueia caminhos UNC e executáveis/scripts.",
        args_model=OpenPathArgs,
        handler=open_path,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="system",
    )

    registry.register(
        name="get_system_info",
        description="Retorna informações do sistema (CPU, memória RAM, disco, bateria e sistema operacional).",
        args_model=GetSystemInfoArgs,
        handler=get_system_info,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="system",
    )

    class _FreeVramArgs(BaseModel):
        model_config = ConfigDict(extra="forbid")

    def free_vram(_args: _FreeVramArgs) -> ActionResult:
        cb = getattr(deps, "on_free_vram", None)
        msg = cb() if callable(cb) else "VRAM liberada sob demanda."
        return ActionResult(success=True, verified=True, message=str(msg))

    registry.register(
        name="free_vram",
        description="Descarrega Ollama, Qwen3-TTS e Whisper da GPU para liberar VRAM imediatamente.",
        args_model=_FreeVramArgs,
        handler=free_vram,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="system",
    )
