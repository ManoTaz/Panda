"""Inicialização opcional e segura do Ollama local em segundo plano (Fase 2.4)."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

import httpx

logger = logging.getLogger("panda.services.ollama_launcher")

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_local_ollama_url(base_url: str) -> bool:
    """Retorna True apenas para URLs HTTP(S) apontando para host local."""
    try:
        parsed = httpx.URL((base_url or "").strip())
        return (
            parsed.scheme in {"http", "https"}
            and not parsed.userinfo
            and (parsed.host or "").lower() in _LOCAL_HOSTS
        )
    except Exception:
        return False


def find_ollama_executable() -> str | None:
    """Localiza o binário `ollama` no PATH ou na pasta padrão do usuário no Windows."""
    found = shutil.which("ollama")
    if found:
        return found
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidate = Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _ping_ollama(base_url: str, timeout_s: float, http_client: Any = None) -> bool:
    url = f"{base_url.rstrip('/')}/api/tags"
    try:
        if http_client is not None:
            resp = http_client.get(url, timeout=timeout_s)
        else:
            with httpx.Client(timeout=timeout_s, trust_env=False) as client:
                resp = client.get(url)
        return int(getattr(resp, "status_code", 0)) == 200
    except Exception:
        return False


def ensure_ollama_running(
    base_url: str,
    *,
    auto_start: bool = True,
    ping_timeout_s: float = 1.5,
    http_client: Any = None,
    executable_finder: Callable[[], str | None] | None = None,
    popen: Callable[..., Any] | None = None,
) -> bool:
    """Garante que o Ollama local esteja em execução sem abrir janela de terminal.

    Retorna `True` se o Ollama já estava ativo ou foi iniciado com sucesso;
    retorna `False` se desabilitado, remoto, binário ausente ou falha ao iniciar
    (sempre registrando apenas aviso em log, sem derrubar o Panda).
    """
    if not auto_start:
        return False
    if not is_local_ollama_url(base_url):
        return False
    if _ping_ollama(base_url, ping_timeout_s, http_client=http_client):
        return True

    finder = executable_finder or find_ollama_executable
    exe = finder()
    if not exe:
        logger.warning(
            "Ollama local não respondeu em %s e o executável não foi encontrado.",
            base_url,
        )
        return False

    launcher = popen or subprocess.Popen
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        launcher(
            [exe, "serve"],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
        )
        logger.info("Ollama iniciado automaticamente em segundo plano: %s serve", exe)
        return True
    except Exception as exc:
        logger.warning("Falha ao iniciar Ollama automaticamente (%s): %s", exe, exc)
        return False


def ensure_ollama_running_async(
    base_url: str,
    *,
    auto_start: bool = True,
    ping_timeout_s: float = 1.5,
) -> threading.Thread | None:
    """Dispara `ensure_ollama_running` em thread daemon sem atrasar a abertura da GUI."""
    if not auto_start or not is_local_ollama_url(base_url):
        return None
    thread = threading.Thread(
        target=ensure_ollama_running,
        kwargs={
            "base_url": base_url,
            "auto_start": auto_start,
            "ping_timeout_s": ping_timeout_s,
        },
        name="PandaOllamaAutostart",
        daemon=True,
    )
    try:
        thread.start()
        return thread
    except RuntimeError as exc:
        logger.warning("Não foi possível iniciar thread de autostart do Ollama: %s", exc)
        return None


__all__ = [
    "ensure_ollama_running",
    "ensure_ollama_running_async",
    "find_ollama_executable",
    "is_local_ollama_url",
]
