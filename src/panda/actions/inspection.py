"""Consultas locais de hardware e metadados, sem acesso ao conteúdo de arquivos."""

from __future__ import annotations

import csv
import os
import platform
import socket
import stat
import subprocess
import time
from collections import deque
from itertools import islice
from pathlib import Path
from typing import Literal

import psutil
from pydantic import BaseModel, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult


class SystemArgs(BaseModel, extra="forbid"):
    section: Literal["summary", "cpu", "memory", "gpu", "disks", "processes",
                     "uptime", "ip", "diagnostics"] = "summary"


class FolderArgs(BaseModel, extra="forbid"):
    path: str = Field(default="", max_length=512)
    limit: int = Field(default=12, ge=1, le=30)


class RecentArgs(FolderArgs):
    query: str = Field(default="", max_length=100)


class ExecutableArgs(BaseModel, extra="forbid"):
    name: str = Field(min_length=1, max_length=120)


def _ok(message, **data):
    return ActionResult(success=True, message=message, data=data,
                        context_updates={"last_inspection": data})


def _fail(message):
    return ActionResult(success=False, message=message, error_code="inspection_unavailable")


def _cpu_name():
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    return platform.processor() or platform.machine()


def _gpu():
    if os.name != "nt":
        return []
    import winreg
    import win32api

    system = Path(win32api.GetSystemDirectory())
    try:
        result = subprocess.run(
            [str(system / "nvidia-smi.exe"), "--query-gpu=name,memory.total,memory.used,utilization.gpu",
             "--format=csv,noheader,nounits"],
            timeout=2, check=True, capture_output=True, text=True, errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW, cwd=system,
        )
        return [dict(name=name, vram_mib=int(total), used_mib=int(used), percent=int(percent))
                for name, total, used, percent in csv.reader(result.stdout.splitlines(), skipinitialspace=True)]
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    cards = []
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    for i in range(16):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base + f"\\{i:04}") as key:
                card = {"name": winreg.QueryValueEx(key, "DriverDesc")[0]}
                cards.append(card)
                size = winreg.QueryValueEx(key, "HardwareInformation.qwMemorySize")[0]
                if isinstance(size, int):
                    card["vram_mib"] = size // 2**20
        except OSError:
            continue
    return cards


def _inspect(args: SystemArgs):
    section = args.section
    data = {"section": section}
    messages = []
    full = section in ("summary", "diagnostics")
    if full or section == "cpu":
        cpu = psutil.cpu_percent(interval=0.1)
        name = _cpu_name()
        data["cpu"] = dict(name=name, cores=psutil.cpu_count(False),
                           logical=psutil.cpu_count(), percent=cpu)
        messages.append(f"CPU {name} com {cpu}% de uso.")
    if full or section == "memory":
        ram = psutil.virtual_memory()
        total = round(ram.total / 2**30, 1)
        data["memory"] = dict(total_gib=total, available_gib=round(ram.available / 2**30, 1),
                              percent=ram.percent)
        messages.append(f"RAM de {total} GiB com {ram.percent}% de uso.")
    if full or section == "gpu":
        data["gpu"] = _gpu()
        for card in data["gpu"]:
            size = card.get("vram_mib")
            if "used_mib" in card:
                messages.append(f"{card['name']} com {card['used_mib']} de {size} MiB de VRAM em uso.")
            else:
                messages.append(card["name"] + (f" com {size} MiB de VRAM." if size else "."))
    if full or section == "disks":
        disks = []
        for part in psutil.disk_partitions()[:16]:
            if os.name == "nt" and "fixed" not in part.opts:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            free = round(usage.free / 2**30, 1)
            disks.append(dict(path=part.mountpoint, free_gib=free,
                              total_gib=round(usage.total / 2**30, 1), percent=usage.percent))
            messages.append(f"{part.mountpoint} tem {free} GiB livres.")
        data["disks"] = disks
    if full or section == "uptime":
        seconds = max(0, int(time.time() - psutil.boot_time()))
        data["uptime_seconds"] = seconds
        messages.append(f"Ligado há {seconds // 3600} horas e {seconds // 60 % 60} minutos.")
    if section in ("processes", "diagnostics"):
        rows = []
        for proc in islice(psutil.process_iter(["name", "memory_info"]), 1024):
            if proc.info["name"] and proc.info["memory_info"]:
                rows.append(dict(name=proc.info["name"], pid=proc.pid,
                                 rss_mib=round(proc.info["memory_info"].rss / 2**20, 1)))
        rows.sort(key=lambda row: row["rss_mib"], reverse=True)
        data["processes"] = rows[:10]
        if rows:
            messages.append("Maior uso de RAM entre os processos consultados é de "
                            f"{rows[0]['name']} com {rows[0]['rss_mib']} MiB.")
    if section == "ip":
        addresses = [a.address for group in psutil.net_if_addrs().values() for a in group
                     if a.family == socket.AF_INET and not a.address.startswith("127.")][:8]
        data["ipv4"] = addresses
        if addresses:
            messages.append("IPv4 local " + ", ".join(addresses) + ".")
    if section == "diagnostics":
        alerts = [key for key in ("cpu", "memory") if data[key]["percent"] >= 90]
        alerts += [d["path"] for d in data["disks"] if d["percent"] >= 90]
        data["alerts"] = alerts
        if alerts:
            messages.append("Uso de pelo menos 90% nesta amostra em " + ", ".join(alerts) + ".")
    return _ok(" ".join(messages), **data) if messages else _fail("Métrica indisponível.")


def _blocked(name: str) -> bool:
    lower = name.casefold()
    return (
        lower.startswith(".") or lower.endswith((" ", ".")) or ":" in lower
        or any(ord(c) < 32 for c in lower)
        or lower in {"$recycle.bin", "system volume information", "protect", "sam", "security"}
        or any(word in lower for word in (
            "password", "senha", "secret", "segredo", "token", "credential", "credencia",
            "vault", "cofre", "wallet", "private", "id_rsa", "id_ed25519", "cookies",
            "login data", "keepass", "bitwarden", "api_key", "apikey", "chave", ".env",
            "user data", "logins.json", "key4.db", "keychain", "id_ecdsa", "id_dsa",
        ))
        or lower.endswith((".pem", ".key", ".pfx", ".p12", ".kdbx", ".kdb", ".lnk", ".url"))
    )


def _local(path: Path) -> bool:
    if (not path.is_absolute() or path.drive.startswith("\\") or ".." in path.parts
            or len(path.parts) > 64 or len(str(path)) > 512):
        return False
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3):
            return False
    return True


def _plain(info):
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT)


_SYSTEM_DIRS = {"appdata", "programdata", "windows"}
_HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM


def _verified(path: Path, *, directory=True) -> bool:
    if not _local(path) or not path.name:
        return False
    current = Path(path.anchor)
    try:
        for part in path.parts[1:]:
            current /= part
            if _blocked(part) or current.is_reserved():
                return False
            info = current.lstat()
            if not _plain(info):
                return False
            if (getattr(info, "st_file_attributes", 0) & _HIDDEN
                    and part.casefold() != "appdata"):
                return False
        if path.resolve(strict=True) != path:
            return False
        return path.is_dir() if directory else path.is_file()
    except (OSError, ValueError):
        return False


def _excluded(deps) -> Path:
    # Resolve the trusted application path once per scan, including Windows short names.
    return Path(deps.config.data_dir).resolve()


def _folders(deps, raw):
    excluded = _excluded(deps)
    roots = [Path(p) for p in deps.config.conversation_roots[:16]
             if not Path(p).is_relative_to(excluded)
             and Path(p).name.casefold() not in _SYSTEM_DIRS and _verified(Path(p))]
    if not raw:
        return roots
    path = Path(raw)
    if not path.anchor:
        matches = [root for root in roots if path.parts and root.name.casefold() == path.parts[0].casefold()]
        if len(matches) == 1:
            path = matches[0].joinpath(*path.parts[1:])
        elif len(roots) == 1:
            path = roots[0] / path
    if path.is_relative_to(excluded):
        return []
    for root in roots:
        if path.is_relative_to(root):
            child = path.relative_to(root)
            if any(p.casefold() in _SYSTEM_DIRS for p in child.parts):
                return []
            if _verified(path):
                return [path]
    return []


def _scan(deps, folders, recursive, query="", exact=False):
    excluded = _excluded(deps)
    queue = deque((folder, 0) for folder in folders)
    deadline = time.monotonic() + 0.7
    budget = 1500
    rows = []
    partial = False
    while queue:
        folder, depth = queue.popleft()
        if time.monotonic() >= deadline:
            return rows, True
        if not _verified(folder):
            continue
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if budget <= 0 or time.monotonic() >= deadline:
                        return rows, True
                    budget -= 1
                    if _blocked(entry.name) or entry.name.casefold() in _SYSTEM_DIRS:
                        continue
                    if Path(entry.path).is_relative_to(excluded):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if not _plain(info) or getattr(info, "st_file_attributes", 0) & _HIDDEN:
                        continue
                    directory = stat.S_ISDIR(info.st_mode)
                    if directory and recursive:
                        if depth < 4:
                            queue.append((Path(entry.path), depth + 1))
                        else:
                            partial = True
                        continue
                    if not directory and not stat.S_ISREG(info.st_mode):
                        continue
                    name = entry.name.casefold()
                    if query not in name or (exact and query != name):
                        continue
                    rows.append(dict(name=entry.name, path=entry.path, directory=directory,
                                     bytes=None if directory else info.st_size,
                                     modified=info.st_mtime))
        except OSError:
            partial = True
    return rows, partial


def _browse(deps, args):
    folders = _folders(deps, args.path)
    if not folders:
        return _fail("Pasta indisponível ou fora das raízes autorizadas.")
    recent = isinstance(args, RecentArgs)
    if not recent and not args.path:
        return _ok("Pastas autorizadas incluem " + ", ".join(p.name for p in folders) + ".",
                   roots=list(map(str, folders)))
    rows, partial = _scan(deps, folders, recent, args.query.casefold() if recent else "")
    if recent:
        rows.sort(key=lambda row: row["modified"], reverse=True)
    else:
        rows.sort(key=lambda row: (not row["directory"], row["name"].casefold()))
    partial |= len(rows) > args.limit
    rows = rows[:args.limit]
    message = ("Encontrei " + ", ".join(r["name"] for r in rows[:5]) + "."
               if rows else "Nenhum item encontrado na consulta.")
    if partial:
        message += " A lista é parcial."
    result = _ok(message, entries=rows, partial=partial, folders=list(map(str, folders)))
    if len(folders) == 1:
        result.context_updates["last_folder"] = str(folders[0])
    return result


def _find_executable(deps, args):
    name = args.name.strip()
    if not name or _blocked(name) or "/" in name or "\\" in name:
        return _fail("Informe apenas o nome do aplicativo.")
    app = deps.apps_repo.get_by_name_or_alias(name)
    target = name.casefold()
    if not target.endswith(".exe"):
        target += ".exe"
    candidates = [Path(app.executable_path)] if app else []
    for proc in islice(psutil.process_iter(["name"]), 1024):
        if (proc.info["name"] or "").casefold() == target:
            try:
                candidates.append(Path(proc.exe()))
            except (OSError, psutil.Error):
                continue
            if len(candidates) >= 8:
                break
    excluded = _excluded(deps)
    for path in candidates:
        if (path.suffix.lower() == ".exe" and not path.is_relative_to(excluded)
                and _verified(path, directory=False)):
            return _ok(f"Encontrei {path}.", executable=str(path))
    rows, _ = _scan(deps, _folders(deps, ""), True, target, exact=True)
    if rows:
        return _ok(f"Encontrei {rows[0]['path']}.", executable=rows[0]["path"])
    return _fail("Não encontrei o executável no cadastro, nos processos ou na busca limitada.")


def register_inspection_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    registry.register("inspect_system", "Consulte CPU, RAM, GPU e VRAM, discos, processos por RAM, "
                      "tempo ligado, IP local ou diagnóstico de uso.", SystemArgs, _inspect,
                      category="inspection")
    registry.register("list_folder", "Liste pastas autorizadas sem path ou itens de uma pasta "
                      "informando path. Apenas metadados.", FolderArgs,
                      lambda args: _browse(deps, args), category="inspection")
    registry.register("find_recent_files", "Localize arquivos por data de modificação nas pastas "
                      "autorizadas. query filtra por trecho do nome.", RecentArgs,
                      lambda args: _browse(deps, args), category="inspection")
    registry.register("find_executable", "Localize um executável pelo nome sem abri-lo.",
                      ExecutableArgs, lambda args: _find_executable(deps, args), category="inspection")
