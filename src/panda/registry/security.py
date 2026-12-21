"""Portão de confirmação de ações sensíveis e guards determinísticos de segurança."""

from __future__ import annotations

import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import psutil
from pydantic import BaseModel, Field

from panda.registry.schema import SafetyLevel, ToolCall
from panda.storage.repositories import normalize_text

AFFIRMATIVE_PHRASES_PTBR: frozenset[str] = frozenset(
    {
        "sim",
        "s",
        "pode",
        "confirmo",
        "confirmar",
        "ok",
        "isso",
        "vai",
        "pode fazer",
        "executar",
        "autorizo",
        "claro",
        "com certeza",
        "manda ver",
        "faz isso",
    }
)

NEGATIVE_PHRASES_PTBR: frozenset[str] = frozenset(
    {
        "nao",
        "n",
        "cancela",
        "cancelar",
        "para",
        "parar",
        "deixa quieto",
        "aborta",
        "abortar",
        "negativo",
        "esquece",
        "nao faz",
        "nao quero",
    }
)

BLOCKED_OPEN_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".exe",
        ".bat",
        ".cmd",
        ".ps1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".wsf",
        ".wsh",
        ".msi",
        ".msp",
        ".com",
        ".scr",
        ".hta",
        ".lnk",
        ".py",
        ".pyw",
        ".reg",
        ".url",
        ".chm",
        ".appref-ms",
        ".psm1",
        ".psd1",
    }
)

BLOCKED_SHELL_INTERPRETERS: frozenset[str] = frozenset(
    {
        "cmd.exe",
        "cmd",
        "powershell.exe",
        "powershell",
        "pwsh.exe",
        "pwsh",
        "wscript.exe",
        "wscript",
        "cscript.exe",
        "cscript",
        "mshta.exe",
        "mshta",
        "rundll32.exe",
        "rundll32",
        "regsvr32.exe",
        "regsvr32",
        "bash.exe",
        "bash",
        "wsl.exe",
        "wsl",
    }
)

PROTECTED_SYSTEM_PROCESSES: frozenset[str] = frozenset(
    {
        "system",
        "idle",
        "system idle process",
        "csrss.exe",
        "wininit.exe",
        "lsass.exe",
        "smss.exe",
        "services.exe",
        "winlogon.exe",
    }
)

_SPECIAL_FOLDER_MAP: dict[str, str] = {
    "downloads": "Downloads",
    "download": "Downloads",
    "documentos": "Documents",
    "documents": "Documents",
    "desktop": "Desktop",
    "area de trabalho": "Desktop",
    "musicas": "Music",
    "music": "Music",
    "imagens": "Pictures",
    "pictures": "Pictures",
    "videos": "Videos",
}

_SHELL_INJECTION_CHARS_RE = re.compile(r'(&&|\|\||[;|<>`\r\n])')


class PendingConfirmation(BaseModel):
    """Solicitação pendente de confirmação explícita pelo usuário."""

    token: str
    action_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    prompt: str
    safety_level: SafetyLevel
    created_at: float
    expires_at: float
    remaining_calls: list[ToolCall] = Field(default_factory=list)
    source: str = "text"
    raw_input: str = ""
    history_id: int | None = None


class ConfirmationGate:
    """Gerencia confirmações pendentes com expiração por TTL."""

    def __init__(
        self,
        ttl_seconds: int = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = max(0, int(ttl_seconds))
        self._clock = clock
        self._active: PendingConfirmation | None = None
        self._last_expired: PendingConfirmation | None = None

    def create(
        self,
        *,
        action_name: str,
        arguments: dict[str, Any],
        prompt: str,
        safety_level: SafetyLevel,
        remaining_calls: list[ToolCall] | None = None,
        source: str = "text",
        raw_input: str = "",
        history_id: int | None = None,
    ) -> PendingConfirmation:
        """Cria e registra uma nova confirmação pendente com token aleatório."""
        now = self._clock()
        pending = PendingConfirmation(
            token=secrets.token_urlsafe(12),
            action_name=action_name,
            arguments=dict(arguments),
            prompt=prompt,
            safety_level=safety_level,
            created_at=now,
            expires_at=now + self.ttl_seconds,
            remaining_calls=list(remaining_calls or []),
            source=source,
            raw_input=raw_input,
            history_id=history_id,
        )
        self._active = pending
        self._last_expired = None
        return pending

    def get_active(self) -> PendingConfirmation | None:
        """Retorna a confirmação ativa ou None se inexistente/expirada."""
        if self._active is None:
            return None
        if self._clock() >= self._active.expires_at:
            self._last_expired = self._active
            self._active = None
            return None
        return self._active

    def pop_expired(self) -> PendingConfirmation | None:
        """Retorna e limpa eventual confirmação recém-expirada."""
        self.get_active()
        expired = self._last_expired
        self._last_expired = None
        return expired

    def resolve(self, token: str, approved: bool) -> PendingConfirmation | None:
        """Consome a confirmação se o token corresponder e ainda não tiver expirado."""
        active = self.get_active()
        if active is None:
            return None
        if active.token != token:
            return None
        self._active = None
        return active

    def clear(self) -> None:
        """Descarta qualquer confirmação pendente."""
        self._active = None
        self._last_expired = None

    @staticmethod
    def is_affirmative_ptbr(text: str) -> bool:
        cleaned = normalize_text(text).strip(" .,!?:;\"'")
        return cleaned in AFFIRMATIVE_PHRASES_PTBR

    @staticmethod
    def is_negative_ptbr(text: str) -> bool:
        cleaned = normalize_text(text).strip(" .,!?:;\"'")
        return cleaned in NEGATIVE_PHRASES_PTBR


def validate_http_url(url: str) -> str:
    """Valida e normaliza URL permitindo exclusivamente esquemas http e https."""
    if not isinstance(url, str):
        raise ValueError("URL inválida.")
    raw = url.strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise ValueError("URL vazia ou com espaços inválidos.")

    if "://" in raw:
        candidate = raw
    else:
        colon_idx = raw.find(":")
        slash_idx = min([i for i in (raw.find("/"), raw.find("?"), raw.find("#")) if i != -1], default=len(raw))
        if colon_idx != -1 and colon_idx < slash_idx:
            after_colon = raw[colon_idx + 1 :]
            port_part = after_colon.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
            if port_part.isdigit():
                candidate = f"https://{raw}"
            else:
                raise ValueError(f"Esquema de URL não permitido: '{raw[:colon_idx]}'.")
        else:
            candidate = f"https://{raw}"

    parsed = urlsplit(candidate)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Esquema de URL não permitido: '{scheme}'.")
    if not parsed.netloc or parsed.hostname is None:
        raise ValueError("URL sem host válido.")

    return parsed.geturl()


def _is_unc_path(raw: str) -> bool:
    normalized = raw.replace("/", "\\")
    return normalized.startswith("\\\\")


def validate_safe_open_path(path: str | Path) -> Path:
    """Valida caminho para abertura segura (bloqueia UNC e extensões executáveis/script)."""
    if path is None:
        raise ValueError("Caminho inválido.")
    raw = str(path).strip().strip('"').strip("'")
    if not raw or "\x00" in raw:
        raise ValueError("Caminho vazio ou inválido.")
    if _is_unc_path(raw):
        raise ValueError("Caminhos UNC de rede não são permitidos.")

    norm_key = normalize_text(raw)
    if norm_key in _SPECIAL_FOLDER_MAP:
        candidate = Path.home() / _SPECIAL_FOLDER_MAP[norm_key]
    else:
        expanded = os.path.expandvars(raw)
        if _is_unc_path(expanded):
            raise ValueError("Caminhos UNC de rede não são permitidos.")
        candidate = Path(expanded).expanduser()

    if _is_unc_path(str(candidate)):
        raise ValueError("Caminhos UNC de rede não são permitidos.")

    is_dir = candidate.exists() and candidate.is_dir()
    if not is_dir and candidate.suffix.lower() in BLOCKED_OPEN_EXTENSIONS:
        raise ValueError(
            f"Extensão não permitida para abertura direta por segurança: '{candidate.suffix}'."
        )

    if not candidate.exists():
        raise FileNotFoundError(f"Arquivo ou pasta não encontrado: '{candidate}'.")

    resolved = candidate.resolve()
    if _is_unc_path(str(resolved)):
        raise ValueError("Caminhos UNC de rede não são permitidos.")
    if not resolved.is_dir() and resolved.suffix.lower() in BLOCKED_OPEN_EXTENSIONS:
        raise ValueError(
            f"Extensão não permitida para abertura direta por segurança: '{resolved.suffix}'."
        )

    return resolved


def is_blocked_shell_interpreter(path_or_name: str | Path) -> bool:
    """Retorna True se o executável informado for um interpretador de shell/script bloqueado."""
    if path_or_name is None:
        return True
    raw = str(path_or_name).strip().strip('"').strip("'")
    if not raw:
        return True
    name = Path(raw).name.casefold()
    stem = Path(raw).stem.casefold()
    return name in BLOCKED_SHELL_INTERPRETERS or stem in BLOCKED_SHELL_INTERPRETERS


def validate_executable_path(path: str | Path) -> Path:
    """Valida executável local para registro/lançamento seguro sem flags ou shell."""
    if path is None:
        raise ValueError("Caminho de executável inválido.")
    raw = str(path).strip()
    if not raw or "\x00" in raw:
        raise ValueError("Caminho de executável vazio ou inválido.")

    # Rejeita argumentos embutidos fora das aspas ou operadores de shell.
    if _SHELL_INJECTION_CHARS_RE.search(raw):
        raise ValueError("Caminho de executável contém caracteres de shell não permitidos.")
    if raw.startswith('"'):
        closing = raw.find('"', 1)
        if closing == -1 or raw[closing + 1 :].strip():
            raise ValueError("Caminho de executável não pode conter argumentos embutidos.")
        cleaned = raw[1:closing]
    else:
        if '"' in raw:
            raise ValueError("Aspas inválidas no caminho do executável.")
        cleaned = raw

    if _is_unc_path(cleaned):
        raise ValueError("Executáveis em caminhos UNC não são permitidos.")

    expanded = os.path.expandvars(cleaned)
    if _is_unc_path(expanded):
        raise ValueError("Executáveis em caminhos UNC não são permitidos.")

    candidate = Path(expanded).expanduser()
    if is_blocked_shell_interpreter(candidate):
        raise ValueError(
            f"Interpretador de shell/script '{candidate.name}' é bloqueado por segurança."
        )

    if candidate.suffix.lower() not in {".exe", ".lnk"}:
        raise ValueError(
            f"Extensão de executável não permitida: '{candidate.suffix}'. Use .exe ou .lnk."
        )

    if not candidate.exists() or not candidate.is_file():
        raise FileNotFoundError(f"Executável não encontrado: '{candidate}'.")

    return candidate.resolve()


def is_protected_system_process(name_or_pid: str | int) -> bool:
    """Impede encerramento de processos críticos do sistema operacional."""
    if isinstance(name_or_pid, bool):
        return False

    if isinstance(name_or_pid, int):
        if name_or_pid in (0, 4):
            return True
        if name_or_pid < 0:
            return False
        try:
            proc_name = psutil.Process(name_or_pid).name().strip().casefold()
        except psutil.Error:
            return False
        return proc_name in PROTECTED_SYSTEM_PROCESSES or f"{proc_name}.exe" in PROTECTED_SYSTEM_PROCESSES

    raw = str(name_or_pid).strip().strip('"')
    if not raw:
        return False
    if raw.isdigit():
        return is_protected_system_process(int(raw))

    norm = Path(raw).name.casefold()
    return norm in PROTECTED_SYSTEM_PROCESSES or f"{norm}.exe" in PROTECTED_SYSTEM_PROCESSES
