"""Deterministic Windows internet actions (open website, web search, favorite sites)."""

from __future__ import annotations

import shutil
import subprocess
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel
from panda.registry.security import is_blocked_shell_interpreter, validate_http_url
from panda.storage.models import FavoriteSite
from panda.storage.repositories import normalize_text

SEARCH_ENGINE_TEMPLATES: dict[str, tuple[str, str]] = {
    "google": ("Google", "https://www.google.com/search?q={query}"),
    "duckduckgo": ("DuckDuckGo", "https://duckduckgo.com/?q={query}"),
    "bing": ("Bing", "https://www.bing.com/search?q={query}"),
    "youtube": ("YouTube", "https://www.youtube.com/results?search_query={query}"),
}


class OpenWebsiteArgs(BaseModel):
    """Argumentos para `open_website`."""

    model_config = ConfigDict(extra="forbid")
    site_or_url: str = Field(
        ...,
        min_length=1,
        description="Nome/apelido de site favorito ou URL http/https.",
    )


class SearchWebArgs(BaseModel):
    """Argumentos para `search_web`."""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(..., min_length=1, description="Termos de busca na web.")
    engine: str | None = Field(
        default=None,
        description="Mecanismo de busca opcional: google, duckduckgo, bing ou youtube.",
    )


class AddFavoriteSiteArgs(BaseModel):
    """Argumentos para `add_favorite_site`."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, description="Nome amigável do site favorito.")
    url: str = Field(..., min_length=1, description="URL http/https do site.")
    aliases: list[str] = Field(default_factory=list, description="Apelidos alternativos.")


def _open_in_browser(
    url: str,
    deps: ActionDependencies,
    *,
    url_opener: Callable[[str], bool] | None = None,
    browser_launcher: Callable[[list[str]], object] | None = None,
) -> tuple[str, str]:
    """Abre a URL usando `default_browser` das preferências do usuário."""
    prefs = deps.settings_repo.get_preferences()
    default_browser = str(prefs.get("default_browser") or "system").strip()
    norm_browser = normalize_text(default_browser)

    if norm_browser in {"", "system", "default", "sistema", "padrao"}:
        opener = url_opener or webbrowser.open
        opener(url)
        return "system", "navegador padrão do sistema"

    registered = deps.apps_repo.get_by_name_or_alias(default_browser)
    exe_path: str | None = None
    launch_args: list[str] = []
    browser_label = default_browser

    if registered is not None:
        exe_path = registered.executable_path
        launch_args = list(registered.launch_args)
        browser_label = registered.name
    else:
        candidate = Path(default_browser)
        if candidate.is_file():
            exe_path = str(candidate)
        else:
            which_hit = shutil.which(default_browser) or shutil.which(f"{default_browser}.exe")
            if which_hit:
                exe_path = which_hit

    if (
        exe_path
        and not is_blocked_shell_interpreter(exe_path)
        and Path(exe_path).suffix.lower() == ".exe"
        and Path(exe_path).is_file()
    ):
        launcher = browser_launcher or (lambda cmd: subprocess.Popen(cmd, shell=False))
        launcher([exe_path, *launch_args, url])
        return exe_path, browser_label

    opener = url_opener or webbrowser.open
    opener(url)
    return "system", "navegador padrão do sistema"


def register_internet_actions(
    registry: FunctionRegistry,
    deps: ActionDependencies,
    *,
    url_opener: Callable[[str], bool] | None = None,
    browser_launcher: Callable[[list[str]], object] | None = None,
) -> None:
    """Registra as ações determinísticas de internet no `FunctionRegistry`."""

    def open_website(args: OpenWebsiteArgs) -> ActionResult:
        raw_target = args.site_or_url.strip()
        favorite = deps.sites_repo.get_by_name_or_alias(raw_target)

        if favorite is not None:
            candidate_url = favorite.url
            label = favorite.name
        else:
            candidate_url = raw_target
            label = raw_target

        try:
            safe_url = validate_http_url(candidate_url)
        except ValueError as exc:
            return ActionResult(
                success=False,
                message=f"URL inválida ou não permitida: {exc}",
                error_code="invalid_url",
            )

        try:
            browser_used, browser_label = _open_in_browser(
                safe_url,
                deps,
                url_opener=url_opener,
                browser_launcher=browser_launcher,
            )
        except OSError as exc:
            return ActionResult(
                success=False,
                message=f"Não foi possível abrir '{safe_url}' no navegador: {exc}",
                error_code="browser_launch_failed",
            )

        return ActionResult(
            success=True,
            message=f"Abrindo {label} no {browser_label}.",
            data={
                "url": safe_url,
                "site_name": favorite.name if favorite is not None else None,
                "browser": browser_used,
            },
            context_updates={"last_site": favorite.name if favorite is not None else safe_url},
        )

    def search_web(args: SearchWebArgs) -> ActionResult:
        query_text = " ".join(args.query.split()).strip()
        if not query_text:
            return ActionResult(
                success=False,
                message="Informe um termo para pesquisar na web.",
                error_code="empty_query",
            )

        prefs = deps.settings_repo.get_preferences()
        raw_engine = (
            args.engine.strip()
            if args.engine and args.engine.strip()
            else str(prefs.get("default_search_engine") or "google")
        )
        engine_key = normalize_text(raw_engine)
        if engine_key not in SEARCH_ENGINE_TEMPLATES:
            supported = ", ".join(SEARCH_ENGINE_TEMPLATES.keys())
            return ActionResult(
                success=False,
                message=f"Mecanismo de busca '{raw_engine}' não suportado. Use: {supported}.",
                error_code="unsupported_search_engine",
            )

        engine_label, template = SEARCH_ENGINE_TEMPLATES[engine_key]
        encoded_query = urllib.parse.quote_plus(query_text)
        search_url = validate_http_url(template.format(query=encoded_query))

        try:
            browser_used, browser_label = _open_in_browser(
                search_url,
                deps,
                url_opener=url_opener,
                browser_launcher=browser_launcher,
            )
        except OSError as exc:
            return ActionResult(
                success=False,
                message=f"Não foi possível abrir a busca no navegador: {exc}",
                error_code="browser_launch_failed",
            )

        return ActionResult(
            success=True,
            message=f"Pesquisando '{query_text}' no {engine_label} ({browser_label}).",
            data={
                "query": query_text,
                "engine": engine_key,
                "url": search_url,
                "browser": browser_used,
            },
            context_updates={"last_site": engine_label},
        )

    def add_favorite_site(args: AddFavoriteSiteArgs) -> ActionResult:
        clean_name = " ".join(args.name.split()).strip()
        try:
            safe_url = validate_http_url(args.url)
        except ValueError as exc:
            return ActionResult(
                success=False,
                message=f"URL inválida para site favorito: {exc}",
                error_code="invalid_url",
            )

        saved = deps.sites_repo.add_or_update(
            FavoriteSite(
                name=clean_name,
                url=safe_url,
                aliases=list(args.aliases),
            )
        )
        return ActionResult(
            success=True,
            message=f"Site favorito '{saved.name}' salvo com sucesso ({saved.url}).",
            data={"site": saved.model_dump()},
            context_updates={"last_site": saved.name},
        )

    registry.register(
        name="open_website",
        description="Abre um site favorito pelo nome/apelido ou uma URL http/https no navegador padrão.",
        args_model=OpenWebsiteArgs,
        handler=open_website,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="internet",
    )

    registry.register(
        name="search_web",
        description="Pesquisa um termo na web usando o mecanismo especificado ou o padrão das preferências (google, duckduckgo, bing, youtube).",
        args_model=SearchWebArgs,
        handler=search_web,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="internet",
    )

    registry.register(
        name="add_favorite_site",
        description="Cadastra ou atualiza um site favorito (URL http/https) com apelidos opcionais.",
        args_model=AddFavoriteSiteArgs,
        handler=add_favorite_site,
        safety_level=SafetyLevel.SAFE,
        requires_confirmation=False,
        category="internet",
    )
