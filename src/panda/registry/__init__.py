"""Registro de funções determinísticas, schemas e segurança do Panda."""

from panda.registry.registry import FunctionRegistry, panda_action
from panda.registry.schema import (
    ActionDependencies,
    ActionNotFoundError,
    ActionResult,
    ActionSpec,
    ActionValidationError,
    RegistryError,
    SafetyLevel,
    ToolCall,
)
from panda.registry.security import (
    BLOCKED_OPEN_EXTENSIONS,
    BLOCKED_SHELL_INTERPRETERS,
    PROTECTED_SYSTEM_PROCESSES,
    ConfirmationGate,
    PendingConfirmation,
    is_blocked_shell_interpreter,
    is_protected_system_process,
    validate_executable_path,
    validate_http_url,
    validate_safe_open_path,
)

__all__ = [
    "ActionDependencies",
    "ActionNotFoundError",
    "ActionResult",
    "ActionSpec",
    "ActionValidationError",
    "BLOCKED_OPEN_EXTENSIONS",
    "BLOCKED_SHELL_INTERPRETERS",
    "ConfirmationGate",
    "FunctionRegistry",
    "PROTECTED_SYSTEM_PROCESSES",
    "PendingConfirmation",
    "RegistryError",
    "SafetyLevel",
    "ToolCall",
    "is_blocked_shell_interpreter",
    "is_protected_system_process",
    "panda_action",
    "validate_executable_path",
    "validate_http_url",
    "validate_safe_open_path",
]
