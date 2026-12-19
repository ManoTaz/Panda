"""Registro extensível de funções, exportação de tools Ollama e validação estrita."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from panda.registry.schema import (
    ActionNotFoundError,
    ActionResult,
    ActionSpec,
    ActionValidationError,
    RegistryError,
    SafetyLevel,
)

ACTION_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_DECORATOR_ATTR = "_panda_action_meta"


class FunctionRegistry:
    """Mantém o catálogo de funções determinísticas disponíveis para o assistente."""

    def __init__(self) -> None:
        self._specs: dict[str, ActionSpec] = {}
        self._schemas: dict[str, tuple[type[BaseModel], dict[str, Any]]] = {}

    def register(
        self,
        name: str,
        description: str,
        args_model: type[BaseModel],
        handler: Callable[[Any], ActionResult],
        *,
        safety_level: SafetyLevel = SafetyLevel.SAFE,
        requires_confirmation: bool = False,
        category: str = "core",
        confirmation_predicate: Callable[[Any], bool] | None = None,
        overwrite: bool = False,
    ) -> ActionSpec:
        """Registra uma nova ação validando nome e modelo Pydantic."""
        if not ACTION_NAME_RE.match(name):
            raise RegistryError(
                f"Nome de ação inválido '{name}'. Use apenas letras minúsculas, dígitos e '_' iniciando por letra."
            )
        if not isinstance(args_model, type) or not issubclass(args_model, BaseModel):
            raise RegistryError(
                f"args_model de '{name}' deve ser uma subclasse de pydantic.BaseModel."
            )
        if name in self._specs and not overwrite:
            raise RegistryError(f"A ação '{name}' já está registrada.")

        spec = ActionSpec(
            name=name,
            description=description.strip(),
            args_model=args_model,
            handler=handler,
            safety_level=safety_level,
            requires_confirmation=requires_confirmation,
            category=category,
            confirmation_predicate=confirmation_predicate,
        )
        self._specs[name] = spec
        self._schemas.pop(name, None)
        return spec

    def register_decorated(
        self,
        fn: Callable[[Any], ActionResult],
        *,
        overwrite: bool = False,
    ) -> ActionSpec:
        """Registra uma função previamente decorada com @panda_action."""
        meta = getattr(fn, _DECORATOR_ATTR, None)
        if not isinstance(meta, dict):
            raise RegistryError(
                f"A função '{getattr(fn, '__name__', fn)}' não possui metadados de @panda_action."
            )
        return self.register(
            name=meta["name"],
            description=meta["description"],
            args_model=meta["args_model"],
            handler=fn,
            safety_level=meta["safety_level"],
            requires_confirmation=meta["requires_confirmation"],
            category=meta["category"],
            confirmation_predicate=meta["confirmation_predicate"],
            overwrite=overwrite,
        )

    def get(self, name: str) -> ActionSpec:
        """Retorna a especificação de uma ação registrada ou lança ActionNotFoundError."""
        spec = self._specs.get(name)
        if spec is None:
            raise ActionNotFoundError(f"Função '{name}' não está registrada.")
        return spec

    def list_specs(self, category: str | None = None) -> list[ActionSpec]:
        """Lista todas as especificações registradas, opcionalmente filtradas por categoria."""
        specs = list(self._specs.values())
        if category is not None:
            return [spec for spec in specs if spec.category == category]
        return specs

    def clear(self) -> None:
        """Remove todas as ações registradas."""
        self._specs.clear()
        self._schemas.clear()

    def export_ollama_tools(self) -> list[dict[str, Any]]:
        """Exporta as funções registradas no formato de tools da API /api/chat do Ollama."""
        tools: list[dict[str, Any]] = []
        for name, spec in self._specs.items():
            cached = self._schemas.get(name)
            # ActionSpec é mutável, inclusive o modelo de argumentos.
            model = spec.args_model
            if cached is None or cached[0] is not model:
                parameters = model.model_json_schema()
                parameters.setdefault("additionalProperties", False)
                self._schemas[name] = (model, parameters)
            else:
                parameters = cached[1]
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": deepcopy(parameters),
                    },
                }
            )
        return tools

    def validate_call(
        self,
        name: str,
        raw_arguments: dict[str, Any] | None,
    ) -> tuple[ActionSpec, BaseModel]:
        """Valida nome e argumentos da chamada, rejeitando extras ou tipos incompatíveis."""
        spec = self.get(name)
        if raw_arguments is None or not isinstance(raw_arguments, dict):
            raise ActionValidationError(
                f"Argumentos inválidos para '{name}': esperado objeto JSON (dict)."
            )

        allowed_keys: set[str] = set(spec.args_model.model_fields.keys())
        for field_info in spec.args_model.model_fields.values():
            if field_info.alias:
                allowed_keys.add(field_info.alias)

        extra_keys = sorted(str(k) for k in raw_arguments.keys() if k not in allowed_keys)
        if extra_keys:
            raise ActionValidationError(
                f"Argumentos desconhecidos para '{name}': {', '.join(extra_keys)}."
            )

        try:
            validated = spec.args_model.model_validate(raw_arguments)
        except ValidationError as exc:
            raise ActionValidationError(
                f"Falha na validação de argumentos para '{name}': {exc}"
            ) from exc

        return spec, validated

    def needs_confirmation(self, spec: ActionSpec, validated_args: BaseModel) -> bool:
        """Indica se a chamada exige confirmação explícita do usuário antes de executar."""
        if spec.safety_level == SafetyLevel.DESTRUCTIVE or spec.requires_confirmation:
            return True
        if spec.confirmation_predicate is not None:
            return bool(spec.confirmation_predicate(validated_args))
        return False

    def __contains__(self, name: str) -> bool:
        return name in self._specs

    def __len__(self) -> int:
        return len(self._specs)


def panda_action(
    *,
    name: str,
    description: str,
    args_model: type[BaseModel],
    registry: FunctionRegistry | None = None,
    safety_level: SafetyLevel = SafetyLevel.SAFE,
    requires_confirmation: bool = False,
    category: str = "core",
    confirmation_predicate: Callable[[Any], bool] | None = None,
    overwrite: bool = False,
) -> Callable[[Callable[[Any], ActionResult]], Callable[[Any], ActionResult]]:
    """Decorador para declarar e opcionalmente registrar uma ação do Panda."""

    def decorator(fn: Callable[[Any], ActionResult]) -> Callable[[Any], ActionResult]:
        setattr(
            fn,
            _DECORATOR_ATTR,
            {
                "name": name,
                "description": description,
                "args_model": args_model,
                "safety_level": safety_level,
                "requires_confirmation": requires_confirmation,
                "category": category,
                "confirmation_predicate": confirmation_predicate,
            },
        )
        if registry is not None:
            registry.register_decorated(fn, overwrite=overwrite)
        return fn

    return decorator
