"""Black-box unit tests for SQLite migrations, repositories, and config reload."""

from __future__ import annotations

import pytest

from panda.config import PandaConfig, load_effective_config
from panda.storage.database import DatabaseManager
from panda.storage.models import (
    CommandHistoryEntry,
    FavoriteSite,
    RegisteredApp,
    Routine,
    RoutineStep,
)
from panda.storage.repositories import (
    DEFAULT_PREFERENCES,
    AppsRepo,
    HistoryRepo,
    RoutinesRepo,
    SettingsRepo,
    SitesRepo,
)


def test_migrations_are_idempotent_and_create_expected_tables(panda_config: PandaConfig) -> None:
    db = DatabaseManager(panda_config.db_path)
    try:
        assert db.applied_migrations() == []

        db.initialize()
        first_applied = db.applied_migrations()
        assert first_applied == [1, 2, 3, 4, 5]

        # Re-running initialize() must not fail or duplicate migration rows
        db.initialize()
        assert db.applied_migrations() == [1, 2, 3, 4, 5]

        with db.transaction() as conn:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            fk_enabled = conn.execute("PRAGMA foreign_keys;").fetchone()[0]

        assert {
            "schema_migrations",
            "long_term_memories",
            "focus_sessions",
            "reminders",
            "settings",
            "registered_apps",
            "favorite_sites",
            "routines",
            "command_history",
        }.issubset(tables)
        assert str(journal_mode).lower() == "wal"
        assert int(fk_enabled) == 1
    finally:
        db.close()


@pytest.mark.parametrize("has_target,has_memories", [(False, False), (True, False), (True, True)])
def test_upgrade_existing_v1(panda_config, has_target, has_memories):
    from panda.storage.database import _migration_v1, _migration_v2
    from panda.storage.models import MemoryEntry
    from panda.storage.repositories import MemoriesRepo

    db = DatabaseManager(panda_config.db_path)
    try:
        with db.transaction() as conn:
            _migration_v1(conn)
            conn.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT)")
            conn.execute("INSERT INTO schema_migrations VALUES (1, CURRENT_TIMESTAMP)")
            conn.execute("""INSERT INTO routines(name, normalized_name, steps_json, created_at, updated_at)
                            VALUES ('Teste', 'teste', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""")
            if has_target:
                conn.execute("ALTER TABLE routines ADD COLUMN target_app TEXT")
                conn.execute("UPDATE routines SET target_app='editor'")
            if has_memories:
                _migration_v2(conn)
        if has_memories:
            MemoriesRepo(db).add(MemoryEntry(content="Preservar", category="fato", title="Teste"))
        SettingsRepo(db).set("wake_word_enabled", True)
        db.close()
        db.initialize()
        db.initialize()
        assert db.applied_migrations() == [1, 2, 3, 4, 5]
        assert SettingsRepo(db).get("wake_word_enabled") is True
        assert [m.content for m in MemoriesRepo(db).list_all()] == (["Preservar"] if has_memories else [])
        with db.transaction() as conn:
            row = conn.execute("SELECT target_app FROM routines WHERE name='Teste'").fetchone()
            assert row[0] == ("editor" if has_target else None)
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        db.close()


def test_settings_repo_crud_preferences_defaults_and_overrides(
    panda_config: PandaConfig,
    settings_repo: SettingsRepo,
) -> None:
    # Defaults when empty
    assert settings_repo.get("missing_key", "fallback") == "fallback"
    assert settings_repo.get_preferences() == DEFAULT_PREFERENCES

    # Set / get / set_many / get_all / delete
    settings_repo.set("custom_flag", {"enabled": True, "count": 3})
    assert settings_repo.get("custom_flag") == {"enabled": True, "count": 3}

    settings_repo.set_many(
        {
            "default_music_service": "local",
            "default_browser": "firefox",
            "default_search_engine": "duckduckgo",
            "local_music_dirs": ["C:\\Musicas", "D:\\Audio"],
            "ollama_model": "llama3.1:8b",
            "tts_backend": "none",
            "ollama_timeout_s": -5,  # invalid for PandaConfig -> should fall back per-field
        }
    )

    prefs = settings_repo.get_preferences()
    assert prefs["default_music_service"] == "local"
    assert prefs["default_browser"] == "firefox"
    assert prefs["default_search_engine"] == "duckduckgo"
    assert prefs["local_music_dirs"] == ["C:\\Musicas", "D:\\Audio"]

    effective = load_effective_config(panda_config, settings_repo)
    assert effective.ollama_model == "llama3.1:8b"
    assert effective.tts_backend == "none"
    assert effective.ollama_timeout_s == panda_config.ollama_timeout_s

    assert settings_repo.delete("custom_flag") is True
    assert settings_repo.delete("custom_flag") is False
    assert settings_repo.get("custom_flag") is None


def test_apps_repo_crud_aliases_and_upsert_discovered_preserves_user_aliases(
    apps_repo: AppsRepo,
) -> None:
    manual = apps_repo.add_or_update(
        RegisteredApp(
            name="Código VS",
            executable_path=r"C:\Program Files\Microsoft VS Code\Code.exe",
            launch_args=["--new-window"],
            aliases=["vscode", "VS Code", "vscode"],
            source="manual",
        )
    )
    assert manual.id is not None
    assert manual.aliases == ["vscode", "VS Code"]
    assert manual.source == "manual"

    # Lookup by normalized accent-insensitive name or alias
    assert apps_repo.get_by_name_or_alias("codigo vs").id == manual.id
    assert apps_repo.get_by_name_or_alias("VSCODE").id == manual.id
    assert apps_repo.get_by_id(manual.id).name == "Código VS"

    # Discovery upsert matching same executable must preserve user aliases & manual source
    updated = apps_repo.upsert_discovered(
        name="Visual Studio Code",
        executable_path=r"c:\program files\microsoft vs code\code.exe",
        aliases=["editor", "VS Code"],
        launch_args=["--ignored-arg"],
    )
    assert updated.id == manual.id
    assert updated.source == "manual"
    assert updated.name == "Código VS"
    assert updated.aliases == ["vscode", "VS Code", "editor"]
    assert updated.launch_args == ["--new-window"]

    # Discovery of brand-new app sets source="discovered"
    discovered = apps_repo.upsert_discovered(
        name="Spotify",
        executable_path=r"C:\Users\User\AppData\Roaming\Spotify\Spotify.exe",
        aliases=["música", "spot"],
    )
    assert discovered.id is not None
    assert discovered.source == "discovered"
    assert apps_repo.get_by_name_or_alias("musica").id == discovered.id

    all_apps = apps_repo.list_all()
    assert len(all_apps) == 2

    assert apps_repo.delete(discovered.id) is True
    assert apps_repo.delete(discovered.id) is False
    assert apps_repo.get_by_id(discovered.id) is None


def test_sites_repo_crud_and_aliases(sites_repo: SitesRepo) -> None:
    site = sites_repo.add_or_update(
        FavoriteSite(
            name="YouTube Música",
            url="https://music.youtube.com",
            aliases=["yt music", "Música YT", "yt music"],
        )
    )
    assert site.id is not None
    assert site.aliases == ["yt music", "Música YT"]

    assert sites_repo.get_by_name_or_alias("youtube musica").id == site.id
    assert sites_repo.get_by_name_or_alias("musica yt").id == site.id
    assert sites_repo.get_by_id(site.id).url == "https://music.youtube.com"

    updated = sites_repo.add_or_update(
        FavoriteSite(
            id=site.id,
            name="YouTube Music",
            url="https://music.youtube.com/explore",
            aliases=["ytm"],
        )
    )
    assert updated.id == site.id
    assert updated.url == "https://music.youtube.com/explore"
    assert len(sites_repo.list_all()) == 1

    assert sites_repo.delete(site.id) is True
    assert sites_repo.get_by_id(site.id) is None


def test_routines_repo_crud_and_trigger_phrases(routines_repo: RoutinesRepo) -> None:
    work_routine = routines_repo.add_or_update(
        Routine(
            name="Modo Trabalho",
            description="Abre ferramentas de trabalho",
            trigger_phrases=["Iniciar modo trabalho", "hora de trabalhar"],
            steps=[
                RoutineStep(action_name="open_app", arguments={"app_name": "VS Code"}),
                RoutineStep(
                    action_name="open_website",
                    arguments={"site_or_url": "github.com"},
                    continue_on_error=True,
                ),
            ],
            enabled=True,
        )
    )
    disabled_routine = routines_repo.add_or_update(
        Routine(
            name="Modo Noturno",
            trigger_phrases=["boa noite"],
            steps=[RoutineStep(action_name="lock_computer", arguments={})],
            enabled=False,
        )
    )

    assert work_routine.id is not None
    assert len(work_routine.steps) == 2
    assert work_routine.steps[1].continue_on_error is True

    found_by_trigger = routines_repo.get_by_name_or_trigger("iniciar modo trabalho")
    assert found_by_trigger is not None
    assert found_by_trigger.id == work_routine.id

    assert routines_repo.get_by_name_or_trigger("boa noite", enabled_only=True) is None
    assert routines_repo.get_by_name_or_trigger("boa noite", enabled_only=False).id == disabled_routine.id

    assert len(routines_repo.list_all()) == 2
    assert [r.name for r in routines_repo.list_all(enabled_only=True)] == ["Modo Trabalho"]

    assert routines_repo.delete(disabled_routine.id) is True
    assert routines_repo.get_by_id(disabled_routine.id) is None


def test_history_repo_record_update_and_filter(history_repo: HistoryRepo) -> None:
    id1 = history_repo.record(
        CommandHistoryEntry(
            source="voice",
            raw_input="Que horas são?",
            transcript="Que horas são?",
            actions=[{"name": "get_datetime", "arguments": {}, "success": True}],
            status="success",
            confirmation_state="none",
            assistant_response="Agora são 10:00.",
            duration_ms=42,
        )
    )
    id2 = history_repo.record(
        CommandHistoryEntry(
            source="text",
            raw_input="Desligar computador",
            status="awaiting_confirmation",
            confirmation_state="pending",
            assistant_response="Você confirma?",
        )
    )

    assert history_repo.update_status(
        id2,
        status="cancelled",
        confirmation_state="rejected",
        assistant_response="Ação cancelada.",
        error_message="Rejeitado pelo usuário",
        duration_ms=120,
    ) is True

    updated = history_repo.get_by_id(id2)
    assert updated is not None
    assert updated.status == "cancelled"
    assert updated.confirmation_state == "rejected"
    assert updated.error_message == "Rejeitado pelo usuário"
    assert updated.duration_ms == 120

    assert len(history_repo.list_recent(limit=1)) == 1
    assert [e.id for e in history_repo.list_recent(status="cancelled")] == [id2]
    assert [e.id for e in history_repo.list_recent(search="horas")] == [id1]


@pytest.mark.parametrize(
    "payload",
    [
        "' OR 1=1 --",
        "'; DROP TABLE registered_apps; --",
        "\" OR \"\"=\"",
        "1; DELETE FROM settings WHERE 1=1; --",
    ],
)
def test_repositories_resist_sql_injection(
    payload: str,
    settings_repo: SettingsRepo,
    apps_repo: AppsRepo,
    sites_repo: SitesRepo,
    routines_repo: RoutinesRepo,
    history_repo: HistoryRepo,
) -> None:
    apps_repo.add_or_update(RegisteredApp(name="Notepad", executable_path=r"C:\Windows\notepad.exe"))
    sites_repo.add_or_update(FavoriteSite(name="GitHub", url="https://github.com"))
    routines_repo.add_or_update(Routine(name="Rotina", steps=[]))
    settings_repo.set("safe_key", "safe_value")
    history_repo.record(CommandHistoryEntry(raw_input="oi", status="reply", assistant_response="olá"))

    assert settings_repo.get(payload) is None
    assert apps_repo.get_by_name_or_alias(payload) is None
    assert sites_repo.get_by_name_or_alias(payload) is None
    assert routines_repo.get_by_name_or_trigger(payload) is None
    assert history_repo.list_recent(search=payload) == []
    assert history_repo.list_recent(status=payload) == []

    # Verify original rows are intact
    assert settings_repo.get("safe_key") == "safe_value"
    assert len(apps_repo.list_all()) == 1
    assert len(sites_repo.list_all()) == 1
    assert len(routines_repo.list_all()) == 1
    assert len(history_repo.list_recent()) == 1
