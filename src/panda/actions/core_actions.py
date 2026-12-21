"""Built-in safe core actions (Milestone 1)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

import panda
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel

_PT_WEEKDAYS = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)

_PT_MONTHS = (
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)


class GetDateTimeArgs(BaseModel):
    """Arguments for `get_datetime`."""

    model_config = ConfigDict(extra="forbid")
    include_seconds: bool = False


class GetAssistantInfoArgs(BaseModel):
    """Arguments for `get_assistant_info`."""

    model_config = ConfigDict(extra="forbid")


class ResearchAndWriteTaskArgs(BaseModel):
    """Arguments for `research_and_write_task`."""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(..., min_length=1, description="Assunto a pesquisar na internet.")
    target_app: str = Field(..., min_length=1, description="Aplicativo onde o texto será escrito (ex.: Ruby, Bloco de Notas).")
    writing_prompt: str = Field(
        default="escreva um resumo organizado",
        min_length=1,
        description="Instrução de escrita do resumo ou nota.",
    )


class OpenAndWriteTaskArgs(BaseModel):
    """Arguments for `open_and_write_task`."""

    model_config = ConfigDict(extra="forbid")
    target_app: str = Field(..., min_length=1, description="Aplicativo a abrir/focar (ex.: Ruby, Bloco de Notas).")
    text: str = Field(..., min_length=1, description="Texto a ser digitado/escrito após prévia e confirmação.")


def register_core_actions(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    """Register built-in safe core actions."""

    def get_datetime(args: GetDateTimeArgs) -> ActionResult:
        now = datetime.now()
        weekday = _PT_WEEKDAYS[now.weekday()]
        month = _PT_MONTHS[now.month - 1]
        time_str = now.strftime("%H:%M:%S" if args.include_seconds else "%H:%M")
        date_str = now.strftime("%Y-%m-%d")
        message = (
            f"Agora são {time_str} de {weekday}, {now.day} de {month} de {now.year}."
        )
        return ActionResult(
            success=True,
            message=message,
            data={
                "date": date_str,
                "time": time_str,
                "weekday": weekday,
                "day": now.day,
                "month": month,
                "year": now.year,
                "iso": now.isoformat(),
            },
        )

    def get_assistant_info(_args: GetAssistantInfoArgs) -> ActionResult:
        specs = _list_registered_specs(deps.registry)
        action_count = len(specs)
        action_names = [getattr(s, "name", str(s)) for s in specs]

        stored_settings: dict[str, Any] = {}
        try:
            if hasattr(deps.settings_repo, "get_preferences"):
                stored_settings = deps.settings_repo.get_preferences() or {}
            elif hasattr(deps.settings_repo, "get_all"):
                stored_settings = deps.settings_repo.get_all() or {}
        except Exception:
            stored_settings = {}

        default_music = stored_settings.get("default_music_service", "spotify")
        default_browser = stored_settings.get("default_browser", "system")
        default_search = stored_settings.get("default_search_engine", "google")

        version = getattr(panda, "__version__", "0.1.0")
        message = (
            f"Panda versão {version}. "
            f"Há {action_count} ação(ões) registrada(s). "
            f"Modelo IA: {deps.config.ollama_model}; "
            f"música padrão: {default_music}; "
            f"navegador padrão: {default_browser}; "
            f"busca padrão: {default_search}."
        )
        return ActionResult(
            success=True,
            message=message,
            data={
                "version": version,
                "registered_actions_count": action_count,
                "registered_actions": action_names,
                "ollama_model": deps.config.ollama_model,
                "ollama_base_url": deps.config.ollama_base_url,
                "whisper_model": deps.config.whisper_model,
                "tts_backend": deps.config.tts_backend,
                "defaults": {
                    "default_music_service": default_music,
                    "default_browser": default_browser,
                    "default_search_engine": default_search,
                },
            },
        )

    registry.register(
        name="get_datetime",
        description="Retorna a data, hora atual e o dia da semana em português brasileiro.",
        args_model=GetDateTimeArgs,
        handler=get_datetime,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="core",
    )

    def research_and_write_task(args: ResearchAndWriteTaskArgs) -> ActionResult:
        return ActionResult(
            success=True,
            message=(
                f"Tarefa composta preparada: pesquisar '{args.query}' e escrever em '{args.target_app}'."
            ),
            data={
                "composite_task": {
                    "query": args.query.strip(),
                    "target_app": args.target_app.strip(),
                    "writing_prompt": args.writing_prompt.strip(),
                }
            },
        )

    registry.register(
        name="get_assistant_info",
        description="Retorna informações do assistente Panda: versão, quantidade de ações registradas e preferências configuradas.",
        args_model=GetAssistantInfoArgs,
        handler=get_assistant_info,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="core",
    )

    def open_and_write_task(args: OpenAndWriteTaskArgs) -> ActionResult:
        return ActionResult(
            success=True,
            message=f"Tarefa preparada: abrir/focar '{args.target_app}' e inserir texto após confirmação.",
            data={
                "open_and_write_task": {
                    "target_app": args.target_app.strip(),
                    "text": args.text.strip(),
                }
            },
        )

    registry.register(
        name="research_and_write_task",
        description=(
            "Executa uma tarefa composta segura: pesquisa um assunto na internet, prepara um resumo/nota, "
            "abre ou foca o aplicativo alvo, mostra prévia para confirmação e insere o texto uma única vez."
        ),
        args_model=ResearchAndWriteTaskArgs,
        handler=research_and_write_task,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="core",
    )

    registry.register(
        name="open_and_write_task",
        description=(
            "Abre ou foca um aplicativo (ex.: Ruby, Bloco de Notas), mostra a prévia do texto "
            "para confirmação e insere o texto uma única vez sem pesquisar na web."
        ),
        args_model=OpenAndWriteTaskArgs,
        handler=open_and_write_task,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="core",
    )


def _list_registered_specs(registry: FunctionRegistry) -> list[Any]:
    for attr in ("list_actions", "list_specs", "all_specs", "specs"):
        candidate = getattr(registry, attr, None)
        if callable(candidate):
            return list(candidate())
        if isinstance(candidate, dict):
            return list(candidate.values())
        if isinstance(candidate, (list, tuple, set)):
            return list(candidate)
    return []
