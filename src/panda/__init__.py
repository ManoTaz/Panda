"""Panda — Assistente de voz desktop em português brasileiro para Windows."""

from panda.config import PandaConfig, load_effective_config
from panda.logging_setup import setup_logging

__version__ = "0.1.0"

__all__ = [
    "PandaConfig",
    "__version__",
    "load_effective_config",
    "setup_logging",
]
