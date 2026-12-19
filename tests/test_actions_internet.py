"""Black-box unit tests for deterministic internet actions."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from panda.actions.internet import register_internet_actions
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies
from panda.storage.models import RegisteredApp


def test_add_favorite_site_and_open_website_by_alias_and_url(
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
) -> None:
    opened_urls: list[str] = []
    register_internet_actions(
        registry,
        action_deps,
        url_opener=lambda url: opened_urls.append(url) or True,
    )

    add_spec, add_args = registry.validate_call(
        "add_favorite_site",
        {
            "name": "GitHub",
            "url": "github.com",
            "aliases": ["git", "repositório"],
        },
    )
    add_res = add_spec.handler(add_args)
    assert add_res.success is True
    assert add_res.data["site"]["url"] == "https://github.com"

    # Open by accent-insensitive alias
    open_spec, open_args = registry.validate_call("open_website", {"site_or_url": "repositorio"})
    open_res = open_spec.handler(open_args)
    assert open_res.success is True
    assert open_res.data["url"] == "https://github.com"
    assert open_res.context_updates == {"last_site": "GitHub"}

    # Open direct bare domain URL
    direct_res = open_spec.handler(
        registry.validate_call("open_website", {"site_or_url": "docs.python.org/3/"})[1]
    )
    assert direct_res.success is True
    assert opened_urls == ["https://github.com", "https://docs.python.org/3/"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "javascript:alert(1)",
        "file:///C:/Windows/win.ini",
        "data:text/html,<h1>x</h1>",
    ],
)
def test_internet_actions_reject_dangerous_schemes(
    bad_url: str,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
) -> None:
    opened_urls: list[str] = []
    register_internet_actions(
        registry,
        action_deps,
        url_opener=lambda url: opened_urls.append(url) or True,
    )

    open_res = registry.get("open_website").handler(
        registry.validate_call("open_website", {"site_or_url": bad_url})[1]
    )
    assert open_res.success is False
    assert open_res.error_code == "invalid_url"

    add_res = registry.get("add_favorite_site").handler(
        registry.validate_call("add_favorite_site", {"name": "Ruim", "url": bad_url})[1]
    )
    assert add_res.success is False
    assert add_res.error_code == "invalid_url"
    assert opened_urls == []


@pytest.mark.parametrize(
    ("engine", "expected_prefix"),
    [
        ("google", "https://www.google.com/search?q=previsao+do+tempo"),
        ("duckduckgo", "https://duckduckgo.com/?q=previsao+do+tempo"),
        ("bing", "https://www.bing.com/search?q=previsao+do+tempo"),
        ("youtube", "https://www.youtube.com/results?search_query=previsao+do+tempo"),
    ],
)
def test_search_web_uses_default_search_engine_and_default_browser(
    engine: str,
    expected_prefix: str,
    tmp_path: Path,
    registry: FunctionRegistry,
    action_deps: ActionDependencies,
) -> None:
    browser_exe = tmp_path / "firefox.exe"
    browser_exe.write_bytes(b"MZ")
    action_deps.apps_repo.add_or_update(
        RegisteredApp(
            name="Firefox",
            executable_path=str(browser_exe),
            launch_args=["--new-tab"],
            aliases=["mozilla"],
        )
    )
    action_deps.settings_repo.set_many(
        {
            "default_search_engine": engine,
            "default_browser": "Firefox",
        }
    )

    launched_cmds: list[list[str]] = []
    register_internet_actions(
        registry,
        action_deps,
        browser_launcher=lambda cmd: launched_cmds.append(list(cmd)) or SimpleNamespace(pid=111),
    )

    spec, args = registry.validate_call("search_web", {"query": "previsao do tempo"})
    res = spec.handler(args)
    assert res.success is True
    assert res.data["engine"] == engine
    assert res.data["url"] == expected_prefix
    assert launched_cmds == [[str(browser_exe), "--new-tab", expected_prefix]]
