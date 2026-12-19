"""Configuração centralizada de logging com saída em console e arquivo rotativo."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from panda.config import default_data_dir

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"


def setup_logging(data_dir: Path | None = None, level: int = logging.INFO) -> logging.Logger:
    """Configura o logger raiz 'panda' com handler de console e arquivo rotativo."""
    target_dir = Path(data_dir) if data_dir is not None else default_data_dir()
    logs_dir = target_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "panda.log"

    panda_logger = logging.getLogger("panda")
    panda_logger.setLevel(level)
    panda_logger.propagate = False

    # Fecha handlers existentes para evitar duplicação e bloqueio de arquivo no Windows.
    for existing in list(panda_logger.handlers):
        panda_logger.removeHandler(existing)
        try:
            existing.close()
        except Exception:
            pass

    formatter = logging.Formatter(LOG_FORMAT)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=2_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)

    panda_logger.addHandler(console_handler)
    panda_logger.addHandler(file_handler)

    return panda_logger
