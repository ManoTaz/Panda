"""Windows application discovery (Registry + Start Menu .lnk) and alias generation."""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from panda.registry.security import is_blocked_shell_interpreter
from panda.storage.models import RegisteredApp
from panda.storage.repositories import AppsRepo, normalize_text

logger = logging.getLogger("panda.services.app_discovery")

COMMON_APP_ALIASES: dict[str, list[str]] = {
    "code": ["vscode", "vs code", "visual studio code", "code"],
    "visual studio code": ["vscode", "vs code", "visual studio code", "code"],
    "chrome": ["chrome", "google chrome"],
    "google chrome": ["chrome", "google chrome"],
    "msedge": ["edge", "microsoft edge", "msedge"],
    "microsoft edge": ["edge", "microsoft edge", "msedge"],
    "firefox": ["firefox", "mozilla firefox"],
    "mozilla firefox": ["firefox", "mozilla firefox"],
    "spotify": ["spotify"],
    "notepad": ["notepad", "bloco de notas"],
    "bloco de notas": ["notepad", "bloco de notas"],
    "calc": ["calc", "calculadora"],
    "calculator": ["calc", "calculadora"],
    "calculadora": ["calc", "calculadora"],
    "mspaint": ["paint", "mspaint"],
    "paint": ["paint", "mspaint"],
    "explorer": ["explorer", "explorador de arquivos", "gerenciador de arquivos"],
    "winword": ["word", "microsoft word", "winword"],
    "microsoft word": ["word", "microsoft word"],
    "excel": ["excel", "microsoft excel"],
    "microsoft excel": ["excel", "microsoft excel"],
    "powerpnt": ["powerpoint", "microsoft powerpoint"],
    "microsoft powerpoint": ["powerpoint", "microsoft powerpoint"],
    "discord": ["discord"],
    "slack": ["slack"],
    "telegram": ["telegram"],
    "whatsapp": ["whatsapp"],
    "steam": ["steam"],
    "vlc": ["vlc", "vlc media player"],
    "obs64": ["obs", "obs studio"],
    "obs studio": ["obs", "obs studio"],
    "7zfm": ["7zip", "7-zip"],
    "winrar": ["winrar"],
    "taskmgr": ["taskmgr", "gerenciador de tarefas"],
    "snippingtool": ["captura", "ferramenta de captura", "snipping tool"],
}

_IGNORED_EXE_NAMES: frozenset[str] = frozenset(
    {
        "unins000.exe",
        "uninstall.exe",
        "uninst.exe",
        "setup.exe",
        "msiexec.exe",
        "update.exe",
        "squirrel.exe",
        "crashreporter.exe",
    }
)


@dataclass(slots=True)
class DiscoveredApp:
    """Representa um aplicativo descoberto no sistema Windows."""

    name: str
    executable_path: str
    launch_args: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    source: str = "discovered"


def generate_app_aliases(name: str, executable_path: str = "") -> list[str]:
    """Gera apelidos naturais (pt-BR e nomes comuns) a partir do nome e executável."""
    candidates: list[str] = []
    clean_name = " ".join(name.split()).strip()
    if clean_name:
        candidates.append(clean_name)
        candidates.append(normalize_text(clean_name))

    exe_path = Path(executable_path) if executable_path else None
    exe_stem = exe_path.stem.strip() if exe_path else ""
    if exe_stem:
        candidates.append(exe_stem)
        candidates.append(normalize_text(exe_stem))

    lookup_keys = [
        normalize_text(clean_name),
        normalize_text(exe_stem),
    ]
    for key in lookup_keys:
        if key in COMMON_APP_ALIASES:
            candidates.extend(COMMON_APP_ALIASES[key])
        else:
            for alias_key, alias_list in COMMON_APP_ALIASES.items():
                if key and (key == alias_key or alias_key in key.split()):
                    candidates.extend(alias_list)

    deduped: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        cleaned = " ".join(str(item).split()).strip()
        if not cleaned:
            continue
        norm = normalize_text(cleaned)
        if norm and norm not in seen:
            seen.add(norm)
            deduped.append(cleaned)
    return deduped


def _clean_registry_exe_value(raw_value: str) -> str | None:
    """Extrai o caminho do executável de valores como `"C:\\app\\foo.exe",0`."""
    if not raw_value:
        return None
    text = raw_value.strip()
    if not text:
        return None

    # Remove sufixo de índice de ícone (,0 / ,-101)
    if "," in text and not text.endswith('"'):
        head, tail = text.rsplit(",", 1)
        if tail.strip().lstrip("-").isdigit():
            text = head.strip()

    if text.startswith('"'):
        closing = text.find('"', 1)
        if closing != -1:
            text = text[1:closing]
    elif " " in text and ".exe " in text.casefold():
        idx = text.casefold().find(".exe ")
        text = text[: idx + 4]

    text = os.path.expandvars(text.strip().strip('"'))
    if not text.lower().endswith(".exe"):
        return None
    if Path(text).name.casefold() in _IGNORED_EXE_NAMES:
        return None
    if is_blocked_shell_interpreter(text):
        return None
    return text


def _default_registry_reader() -> list[tuple[str, str]]:
    """Lê entradas `(display_name, executable_path)` do Registro do Windows via `winreg`."""
    try:
        import winreg
    except ImportError:
        return []

    entries: list[tuple[str, str]] = []
    uninstall_roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]

    for hive, subkey_path in uninstall_roots:
        try:
            with winreg.OpenKey(hive, subkey_path) as parent_key:
                subkey_count = winreg.QueryInfoKey(parent_key)[0]
                for idx in range(subkey_count):
                    try:
                        sub_name = winreg.EnumKey(parent_key, idx)
                        with winreg.OpenKey(parent_key, sub_name) as app_key:
                            display_name = _read_reg_str(winreg, app_key, "DisplayName")
                            if not display_name:
                                continue
                            display_icon = _read_reg_str(winreg, app_key, "DisplayIcon")
                            exe_path = _clean_registry_exe_value(display_icon or "")
                            if not exe_path:
                                install_loc = _read_reg_str(winreg, app_key, "InstallLocation")
                                if install_loc:
                                    exe_path = _find_exe_in_install_dir(
                                        install_loc, display_name
                                    )
                            if exe_path and Path(exe_path).is_file():
                                entries.append((display_name, exe_path))
                    except OSError:
                        continue
        except OSError:
            continue

    app_paths_roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    ]
    for hive, subkey_path in app_paths_roots:
        try:
            with winreg.OpenKey(hive, subkey_path) as parent_key:
                subkey_count = winreg.QueryInfoKey(parent_key)[0]
                for idx in range(subkey_count):
                    try:
                        exe_key_name = winreg.EnumKey(parent_key, idx)
                        with winreg.OpenKey(parent_key, exe_key_name) as app_key:
                            raw_default = _read_reg_str(winreg, app_key, "")
                            exe_path = _clean_registry_exe_value(raw_default or "")
                            if exe_path and Path(exe_path).is_file():
                                app_name = Path(exe_key_name).stem or Path(exe_path).stem
                                entries.append((app_name, exe_path))
                    except OSError:
                        continue
        except OSError:
            continue

    return entries


def _read_reg_str(winreg_mod: Any, key: Any, value_name: str) -> str | None:
    try:
        value, _reg_type = winreg_mod.QueryValueEx(key, value_name)
    except OSError:
        return None
    if isinstance(value, str):
        return value.strip()
    return None


def _find_exe_in_install_dir(install_dir: str, display_name: str) -> str | None:
    cleaned = os.path.expandvars(install_dir.strip().strip('"'))
    directory = Path(cleaned)
    try:
        if not directory.is_dir():
            return None
    except OSError:
        return None

    norm_display = normalize_text(display_name)
    candidates: list[Path] = []
    try:
        for item in directory.iterdir():
            if not item.is_file() or item.suffix.lower() != ".exe":
                continue
            if item.name.casefold() in _IGNORED_EXE_NAMES:
                continue
            if is_blocked_shell_interpreter(item):
                continue
            if normalize_text(item.stem) == norm_display:
                return str(item)
            candidates.append(item)
    except OSError:
        return None

    if len(candidates) == 1:
        return str(candidates[0])
    return None


def _default_shortcut_resolver(lnk_path: Path) -> tuple[str, list[str]] | None:
    """Resolve um atalho `.lnk` via WScript.Shell COM."""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None

    com_initialized = False
    try:
        pythoncom.CoInitialize()
        com_initialized = True
        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortcut(str(lnk_path))
        target = str(getattr(shortcut, "TargetPath", "") or "").strip()
        args_raw = str(getattr(shortcut, "Arguments", "") or "").strip()
        if not target:
            return None
        args = [part for part in args_raw.split() if part] if args_raw else []
        return target, args
    except Exception as exc:
        logger.debug("Falha ao resolver atalho %s via COM: %s", lnk_path, exc)
        return None
    finally:
        if com_initialized:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def default_start_menu_dirs() -> list[Path]:
    """Retorna os diretórios padrão do Menu Iniciar no Windows."""
    dirs: list[Path] = []
    for env_var, rel in (
        ("ProgramData", r"Microsoft\Windows\Start Menu\Programs"),
        ("APPDATA", r"Microsoft\Windows\Start Menu\Programs"),
    ):
        base = os.environ.get(env_var)
        if base:
            candidate = Path(base) / rel
            try:
                if candidate.is_dir():
                    dirs.append(candidate)
            except (OSError, PermissionError):
                logger.debug("Sem acesso ao diretório do Menu Iniciar %s", candidate)
                continue
    return dirs


def _iter_lnk_files(root: Path) -> list[Path]:
    """Percorre recursivamente arquivos `.lnk` ignorando diretórios sem permissão."""
    results: list[Path] = []
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file() and entry.name.lower().endswith(".lnk"):
                            results.append(Path(entry.path))
                    except (OSError, PermissionError):
                        continue
        except (OSError, PermissionError):
            logger.debug("Ignorando pasta inacessível no Menu Iniciar: %s", current)
            continue
    return results


class AppDiscoveryService:
    """Serviço determinístico de descoberta de aplicativos instalados no Windows."""

    def __init__(
        self,
        *,
        registry_reader: Callable[[], list[tuple[str, str]]] | None = None,
        start_menu_dirs: list[Path] | None = None,
        shortcut_resolver: Callable[[Path], tuple[str, list[str]] | None] | None = None,
        which_resolver: Callable[[str], str | None] | None = None,
    ) -> None:
        self._registry_reader = registry_reader or _default_registry_reader
        self._start_menu_dirs = start_menu_dirs
        self._shortcut_resolver = shortcut_resolver or _default_shortcut_resolver
        self._which_resolver = which_resolver or shutil.which

    def scan_registry(self) -> list[DiscoveredApp]:
        """Lê aplicativos instalados a partir do Registro do Windows."""
        discovered: list[DiscoveredApp] = []
        for raw_name, raw_exe in self._registry_reader():
            name = " ".join(str(raw_name).split()).strip()
            exe_path = str(raw_exe).strip()
            if not name or not exe_path:
                continue
            if is_blocked_shell_interpreter(exe_path) or is_blocked_shell_interpreter(name):
                continue
            if Path(exe_path).name.casefold() in _IGNORED_EXE_NAMES:
                continue
            discovered.append(
                DiscoveredApp(
                    name=name,
                    executable_path=exe_path,
                    aliases=generate_app_aliases(name, exe_path),
                    source="discovered",
                )
            )
        return discovered

    def scan_start_menu(self) -> list[DiscoveredApp]:
        """Varre atalhos `.lnk` do Menu Iniciar do Windows."""
        dirs = (
            self._start_menu_dirs
            if self._start_menu_dirs is not None
            else default_start_menu_dirs()
        )
        discovered: list[DiscoveredApp] = []
        for root in dirs:
            try:
                if not root.is_dir():
                    continue
            except (OSError, PermissionError):
                logger.debug("Ignorando diretório do Menu Iniciar sem permissão: %s", root)
                continue
            for lnk_path in _iter_lnk_files(root):
                name = " ".join(lnk_path.stem.split()).strip()
                if not name:
                    continue
                lower_name = normalize_text(name)
                if "uninstall" in lower_name or "desinstalar" in lower_name:
                    continue

                resolved = self._shortcut_resolver(lnk_path)
                if resolved is not None:
                    target_path, launch_args = resolved
                else:
                    target_path, launch_args = str(lnk_path), []

                if is_blocked_shell_interpreter(target_path) or is_blocked_shell_interpreter(name):
                    continue
                if Path(target_path).name.casefold() in _IGNORED_EXE_NAMES:
                    continue

                discovered.append(
                    DiscoveredApp(
                        name=name,
                        executable_path=target_path,
                        launch_args=list(launch_args),
                        aliases=generate_app_aliases(name, target_path),
                        source="discovered",
                    )
                )
        return discovered

    def discover_all(self) -> list[DiscoveredApp]:
        """Combina Registro e Menu Iniciar com deduplicação e mesclagem de apelidos."""
        by_key: dict[str, DiscoveredApp] = {}
        by_name: dict[str, str] = {}

        for item in [*self.scan_registry(), *self.scan_start_menu()]:
            exe_key = item.executable_path.strip().casefold()
            name_key = normalize_text(item.name)
            existing_key = exe_key if exe_key in by_key else by_name.get(name_key)

            if existing_key is not None and existing_key in by_key:
                existing = by_key[existing_key]
                merged_aliases = _merge_aliases(existing.aliases, item.aliases)
                existing.aliases = merged_aliases
                if not existing.launch_args and item.launch_args:
                    existing.launch_args = list(item.launch_args)
                continue

            by_key[exe_key] = item
            if name_key:
                by_name[name_key] = exe_key

        return sorted(by_key.values(), key=lambda app: app.name.casefold())

    def sync_to_repo(self, apps_repo: AppsRepo) -> list[RegisteredApp]:
        """Executa a descoberta e persiste via `upsert_discovered` preservando apelidos do usuário."""
        synced: list[RegisteredApp] = []
        for item in self.discover_all():
            saved = apps_repo.upsert_discovered(
                name=item.name,
                executable_path=item.executable_path,
                aliases=item.aliases,
                launch_args=item.launch_args,
            )
            synced.append(saved)
        return synced

    def resolve_from_system(self, app_name: str) -> DiscoveredApp | None:
        """Tenta localizar um aplicativo pelos apelidos comuns, descoberta local ou PATH."""
        norm_query = normalize_text(app_name)
        if not norm_query or is_blocked_shell_interpreter(app_name):
            return None

        for item in self.discover_all():
            if normalize_text(item.name) == norm_query:
                return item
            if any(normalize_text(alias) == norm_query for alias in item.aliases):
                return item

        # Tentativa por correspondência parcial se não encontrou exata
        for item in self.discover_all():
            if norm_query in normalize_text(item.name):
                return item
            if any(norm_query in normalize_text(alias) for alias in item.aliases):
                return item

        # Tentativa via PATH usando o próprio nome ou apelidos mapeados
        candidates = [app_name.strip()]
        for key, aliases in COMMON_APP_ALIASES.items():
            if norm_query == key or any(normalize_text(a) == norm_query for a in aliases):
                candidates.append(key)
                candidates.extend(aliases)

        for candidate in candidates:
            if is_blocked_shell_interpreter(candidate):
                continue
            found = self._which_resolver(candidate)
            if found and not is_blocked_shell_interpreter(found):
                return DiscoveredApp(
                    name=Path(found).stem,
                    executable_path=found,
                    aliases=generate_app_aliases(Path(found).stem, found),
                    source="discovered",
                )
        return None


def _merge_aliases(first: list[str], second: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in [*first, *second]:
        cleaned = " ".join(str(raw).split()).strip()
        if not cleaned:
            continue
        norm = normalize_text(cleaned)
        if norm and norm not in seen:
            seen.add(norm)
            result.append(cleaned)
    return result
