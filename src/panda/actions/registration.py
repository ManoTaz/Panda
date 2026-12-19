"""Central action registration wiring M1 core actions and optional M2 domain actions."""

from __future__ import annotations

import importlib
import importlib.util

from panda.actions.core_actions import register_core_actions
from panda.actions.inspection import register_inspection_actions
from panda.actions.screenshots import register_screenshot
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies


def register_all_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Register built-in core actions and auto-discover Milestone 2 domain actions."""
    register_core_actions(registry, deps)
    register_inspection_actions(registry, deps)
    register_screenshot(registry, deps)

    if importlib.util.find_spec("panda.actions.domain_registry") is not None:
        domain_registry = importlib.import_module("panda.actions.domain_registry")
        domain_registry.register_domain_actions(registry, deps)


__all__ = [
    "ActionDependencies",
    "register_all_actions",
]
