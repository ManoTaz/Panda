"""Repositórios SQLite tipados com queries estritamente parametrizadas."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

from panda.storage.database import DatabaseManager
from panda.storage.models import (
    CommandHistoryEntry,
    FavoriteSite,
    FocusSessionRecord,
    MemoryEntry,
    RegisteredApp,
    ReminderEntry,
    Routine,
    RoutineStep,
)

DEFAULT_PREFERENCES: dict[str, Any] = {
    "default_browser": "system",
    "default_search_engine": "google",
    "default_music_service": "spotify",
    "local_music_dirs": [],
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_text(text: str) -> str:
    """Normaliza texto removendo acentos, ajustando caixa e colapsando espaços."""
    decomposed = unicodedata.normalize("NFKD", text)
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_marks.casefold().split())


def _dedupe_strings(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        cleaned = " ".join(str(raw).split()).strip()
        if not cleaned:
            continue
        norm = normalize_text(cleaned)
        if norm and norm not in seen:
            seen.add(norm)
            result.append(cleaned)
    return result


class SettingsRepo:
    """Repositório chave-valor JSON para configurações e preferências."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def get(self, key: str, default: Any = None) -> Any:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT value_json FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return default
        return json.loads(row["value_json"])

    def set(self, key: str, value: Any) -> None:
        now = _utc_now_iso()
        payload = json.dumps(value, ensure_ascii=False)
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, payload, now),
            )

    def get_all(self) -> dict[str, Any]:
        with self._db.transaction() as conn:
            rows = conn.execute("SELECT key, value_json FROM settings ORDER BY key ASC").fetchall()
        return {str(row["key"]): json.loads(row["value_json"]) for row in rows}

    def set_many(self, values: dict[str, Any]) -> None:
        now = _utc_now_iso()
        with self._db.transaction() as conn:
            for key, value in values.items():
                payload = json.dumps(value, ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO settings (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (key, payload, now),
                )

    def delete(self, key: str) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            return cur.rowcount > 0

    def get_preferences(self) -> dict[str, Any]:
        all_settings = self.get_all()
        prefs: dict[str, Any] = {
            "default_browser": DEFAULT_PREFERENCES["default_browser"],
            "default_search_engine": DEFAULT_PREFERENCES["default_search_engine"],
            "default_music_service": DEFAULT_PREFERENCES["default_music_service"],
            "local_music_dirs": list(DEFAULT_PREFERENCES["local_music_dirs"]),
        }
        for key in DEFAULT_PREFERENCES:
            if key in all_settings and all_settings[key] is not None:
                prefs[key] = all_settings[key]
        if not isinstance(prefs["local_music_dirs"], list):
            prefs["local_music_dirs"] = []
        return prefs


class AppsRepo:
    """Repositório de aplicativos cadastrados e descobertos."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> RegisteredApp:
        return RegisteredApp(
            id=int(row["id"]),
            name=str(row["name"]),
            normalized_name=str(row["normalized_name"]),
            executable_path=str(row["executable_path"]),
            launch_args=json.loads(row["launch_args_json"]),
            aliases=json.loads(row["aliases_json"]),
            source=row["source"],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def add_or_update(self, app: RegisteredApp) -> RegisteredApp:
        now = _utc_now_iso()
        clean_name = " ".join(app.name.split()).strip()
        norm_name = normalize_text(clean_name)
        aliases = _dedupe_strings(app.aliases)
        launch_args = [str(arg) for arg in app.launch_args]
        args_json = json.dumps(launch_args, ensure_ascii=False)
        aliases_json = json.dumps(aliases, ensure_ascii=False)

        with self._db.transaction() as conn:
            existing: sqlite3.Row | None = None
            if app.id is not None:
                existing = conn.execute(
                    "SELECT * FROM registered_apps WHERE id = ?",
                    (app.id,),
                ).fetchone()
            if existing is None:
                existing = conn.execute(
                    "SELECT * FROM registered_apps WHERE name = ? OR normalized_name = ?",
                    (clean_name, norm_name),
                ).fetchone()

            if existing is not None:
                app_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE registered_apps
                    SET name = ?,
                        normalized_name = ?,
                        executable_path = ?,
                        launch_args_json = ?,
                        aliases_json = ?,
                        source = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        norm_name,
                        app.executable_path,
                        args_json,
                        aliases_json,
                        app.source,
                        now,
                        app_id,
                    ),
                )
            else:
                created_at = app.created_at or now
                cur = conn.execute(
                    """
                    INSERT INTO registered_apps (
                        name, normalized_name, executable_path,
                        launch_args_json, aliases_json, source,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_name,
                        norm_name,
                        app.executable_path,
                        args_json,
                        aliases_json,
                        app.source,
                        created_at,
                        now,
                    ),
                )
                app_id = int(cur.lastrowid)

            row = conn.execute(
                "SELECT * FROM registered_apps WHERE id = ?",
                (app_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_model(row)

    def upsert_discovered(
        self,
        name: str,
        executable_path: str,
        aliases: list[str] | None = None,
        launch_args: list[str] | None = None,
    ) -> RegisteredApp:
        """Insere ou atualiza um app descoberto preservando apelidos e origem manual do usuário."""
        clean_name = " ".join(name.split()).strip()
        norm_name = normalize_text(clean_name)
        norm_exe = executable_path.strip().casefold()
        new_aliases = aliases or []
        new_args = launch_args or []

        with self._db.transaction() as conn:
            rows = conn.execute("SELECT * FROM registered_apps").fetchall()
            matched_row: sqlite3.Row | None = None
            for row in rows:
                if str(row["executable_path"]).strip().casefold() == norm_exe:
                    matched_row = row
                    break
            if matched_row is None:
                for row in rows:
                    if str(row["normalized_name"]) == norm_name:
                        matched_row = row
                        break

            if matched_row is not None:
                existing = self._row_to_model(matched_row)
                merged_aliases = _dedupe_strings([*existing.aliases, *new_aliases])
                merged_args = existing.launch_args if existing.launch_args else list(new_args)
                updated = RegisteredApp(
                    id=existing.id,
                    name=existing.name,
                    executable_path=executable_path,
                    launch_args=merged_args,
                    aliases=merged_aliases,
                    source=existing.source,
                    created_at=existing.created_at,
                )
                return self.add_or_update(updated)

            created = RegisteredApp(
                name=clean_name,
                executable_path=executable_path,
                launch_args=list(new_args),
                aliases=_dedupe_strings(new_aliases),
                source="discovered",
            )
            return self.add_or_update(created)

    def get_by_id(self, app_id: int) -> RegisteredApp | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM registered_apps WHERE id = ?",
                (app_id,),
            ).fetchone()
        return self._row_to_model(row) if row is not None else None

    def get_by_name_or_alias(self, query: str) -> RegisteredApp | None:
        norm_query = normalize_text(query)
        if not norm_query:
            return None

        with self._db.transaction() as conn:
            exact_row = conn.execute(
                "SELECT * FROM registered_apps WHERE normalized_name = ?",
                (norm_query,),
            ).fetchone()
            if exact_row is not None:
                return self._row_to_model(exact_row)

            all_rows = conn.execute("SELECT * FROM registered_apps ORDER BY id ASC").fetchall()

        for row in all_rows:
            app = self._row_to_model(row)
            if any(normalize_text(alias) == norm_query for alias in app.aliases):
                return app
        return None

    def list_all(self) -> list[RegisteredApp]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM registered_apps ORDER BY name COLLATE NOCASE ASC"
            ).fetchall()
        return [self._row_to_model(row) for row in rows]

    def delete(self, app_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM registered_apps WHERE id = ?", (app_id,))
            return cur.rowcount > 0


class SitesRepo:
    """Repositório de sites favoritos."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> FavoriteSite:
        return FavoriteSite(
            id=int(row["id"]),
            name=str(row["name"]),
            normalized_name=str(row["normalized_name"]),
            url=str(row["url"]),
            aliases=json.loads(row["aliases_json"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def add_or_update(self, site: FavoriteSite) -> FavoriteSite:
        now = _utc_now_iso()
        clean_name = " ".join(site.name.split()).strip()
        norm_name = normalize_text(clean_name)
        aliases = _dedupe_strings(site.aliases)
        aliases_json = json.dumps(aliases, ensure_ascii=False)

        with self._db.transaction() as conn:
            existing: sqlite3.Row | None = None
            if site.id is not None:
                existing = conn.execute(
                    "SELECT * FROM favorite_sites WHERE id = ?",
                    (site.id,),
                ).fetchone()
            if existing is None:
                existing = conn.execute(
                    "SELECT * FROM favorite_sites WHERE name = ? OR normalized_name = ?",
                    (clean_name, norm_name),
                ).fetchone()

            if existing is not None:
                site_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE favorite_sites
                    SET name = ?,
                        normalized_name = ?,
                        url = ?,
                        aliases_json = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (clean_name, norm_name, site.url, aliases_json, now, site_id),
                )
            else:
                created_at = site.created_at or now
                cur = conn.execute(
                    """
                    INSERT INTO favorite_sites (
                        name, normalized_name, url, aliases_json, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (clean_name, norm_name, site.url, aliases_json, created_at, now),
                )
                site_id = int(cur.lastrowid)

            row = conn.execute(
                "SELECT * FROM favorite_sites WHERE id = ?",
                (site_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_model(row)

    def get_by_id(self, site_id: int) -> FavoriteSite | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM favorite_sites WHERE id = ?",
                (site_id,),
            ).fetchone()
        return self._row_to_model(row) if row is not None else None

    def get_by_name_or_alias(self, query: str) -> FavoriteSite | None:
        norm_query = normalize_text(query)
        if not norm_query:
            return None

        with self._db.transaction() as conn:
            exact_row = conn.execute(
                "SELECT * FROM favorite_sites WHERE normalized_name = ?",
                (norm_query,),
            ).fetchone()
            if exact_row is not None:
                return self._row_to_model(exact_row)

            all_rows = conn.execute("SELECT * FROM favorite_sites ORDER BY id ASC").fetchall()

        for row in all_rows:
            site = self._row_to_model(row)
            if any(normalize_text(alias) == norm_query for alias in site.aliases):
                return site
        return None

    def list_all(self) -> list[FavoriteSite]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM favorite_sites ORDER BY name COLLATE NOCASE ASC"
            ).fetchall()
        return [self._row_to_model(row) for row in rows]

    def delete(self, site_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM favorite_sites WHERE id = ?", (site_id,))
            return cur.rowcount > 0


class RoutinesRepo:
    """Repositório de rotinas multi-ação."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> Routine:
        raw_steps = json.loads(row["steps_json"])
        steps = [RoutineStep.model_validate(item) for item in raw_steps]
        target_app_raw = row["target_app"] if "target_app" in row.keys() else None
        target_app = str(target_app_raw).strip() or None if target_app_raw is not None else None
        return Routine(
            id=int(row["id"]),
            name=str(row["name"]),
            normalized_name=str(row["normalized_name"]),
            description=str(row["description"]),
            trigger_phrases=json.loads(row["trigger_phrases_json"]),
            steps=steps,
            target_app=target_app,
            enabled=bool(row["enabled"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def add_or_update(self, routine: Routine) -> Routine:
        now = _utc_now_iso()
        clean_name = " ".join(routine.name.split()).strip()
        norm_name = normalize_text(clean_name)
        triggers = _dedupe_strings(routine.trigger_phrases)
        triggers_json = json.dumps(triggers, ensure_ascii=False)
        steps_json = json.dumps(
            [step.model_dump() for step in routine.steps],
            ensure_ascii=False,
        )
        enabled_int = 1 if routine.enabled else 0
        target_app = routine.target_app.strip() or None if routine.target_app else None

        with self._db.transaction() as conn:
            existing: sqlite3.Row | None = None
            if routine.id is not None:
                existing = conn.execute(
                    "SELECT * FROM routines WHERE id = ?",
                    (routine.id,),
                ).fetchone()
            if existing is None:
                existing = conn.execute(
                    "SELECT * FROM routines WHERE name = ? OR normalized_name = ?",
                    (clean_name, norm_name),
                ).fetchone()

            if existing is not None:
                routine_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE routines
                    SET name = ?,
                        normalized_name = ?,
                        description = ?,
                        trigger_phrases_json = ?,
                        steps_json = ?,
                        target_app = ?,
                        enabled = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        norm_name,
                        routine.description,
                        triggers_json,
                        steps_json,
                        target_app,
                        enabled_int,
                        now,
                        routine_id,
                    ),
                )
            else:
                created_at = routine.created_at or now
                cur = conn.execute(
                    """
                    INSERT INTO routines (
                        name, normalized_name, description, trigger_phrases_json,
                        steps_json, target_app, enabled, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_name,
                        norm_name,
                        routine.description,
                        triggers_json,
                        steps_json,
                        target_app,
                        enabled_int,
                        created_at,
                        now,
                    ),
                )
                routine_id = int(cur.lastrowid)

            row = conn.execute(
                "SELECT * FROM routines WHERE id = ?",
                (routine_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_model(row)

    def get_by_id(self, routine_id: int) -> Routine | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM routines WHERE id = ?",
                (routine_id,),
            ).fetchone()
        return self._row_to_model(row) if row is not None else None

    def get_by_name_or_trigger(
        self,
        query: str,
        *,
        enabled_only: bool = False,
    ) -> Routine | None:
        norm_query = normalize_text(query)
        if not norm_query:
            return None

        sql = "SELECT * FROM routines"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id ASC"

        with self._db.transaction() as conn:
            rows = conn.execute(sql).fetchall()

        for row in rows:
            routine = self._row_to_model(row)
            if routine.normalized_name == norm_query:
                return routine
            if any(normalize_text(phrase) == norm_query for phrase in routine.trigger_phrases):
                return routine
        return None

    def list_all(self, *, enabled_only: bool = False) -> list[Routine]:
        sql = "SELECT * FROM routines"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY name COLLATE NOCASE ASC"

        with self._db.transaction() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._row_to_model(row) for row in rows]

    def delete(self, routine_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM routines WHERE id = ?", (routine_id,))
            return cur.rowcount > 0


class HistoryRepo:
    """Repositório de histórico de comandos e auditoria."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> CommandHistoryEntry:
        return CommandHistoryEntry(
            id=int(row["id"]),
            created_at=str(row["created_at"]),
            source=str(row["source"]),
            raw_input=str(row["raw_input"]),
            transcript=row["transcript"],
            actions=json.loads(row["actions_json"]),
            status=str(row["status"]),
            confirmation_state=str(row["confirmation_state"]),
            assistant_response=str(row["assistant_response"]),
            error_message=row["error_message"],
            duration_ms=int(row["duration_ms"]),
            reasoning_metrics=json.loads(row["reasoning_json"]),
        )

    def record(self, entry: CommandHistoryEntry) -> int:
        created_at = entry.created_at or _utc_now_iso()
        actions_json = json.dumps(entry.actions, ensure_ascii=False)
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO command_history (
                    created_at, source, raw_input, transcript, actions_json,
                    status, confirmation_state, assistant_response,
                    error_message, duration_ms, reasoning_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    entry.source,
                    entry.raw_input,
                    entry.transcript,
                    actions_json,
                    entry.status,
                    entry.confirmation_state,
                    entry.assistant_response,
                    entry.error_message,
                    int(entry.duration_ms),
                    json.dumps(entry.reasoning_metrics, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def update_status(
        self,
        history_id: int,
        *,
        status: str,
        confirmation_state: str | None = None,
        assistant_response: str | None = None,
        error_message: str | None = None,
        actions: list[dict[str, Any]] | None = None,
        duration_ms: int | None = None,
    ) -> bool:
        assignments = ["status = ?"]
        params: list[Any] = [status]

        if confirmation_state is not None:
            assignments.append("confirmation_state = ?")
            params.append(confirmation_state)
        if assistant_response is not None:
            assignments.append("assistant_response = ?")
            params.append(assistant_response)
        if error_message is not None:
            assignments.append("error_message = ?")
            params.append(error_message)
        if actions is not None:
            assignments.append("actions_json = ?")
            params.append(json.dumps(actions, ensure_ascii=False))
        if duration_ms is not None:
            assignments.append("duration_ms = ?")
            params.append(int(duration_ms))

        params.append(history_id)
        sql = f"UPDATE command_history SET {', '.join(assignments)} WHERE id = ?"
        with self._db.transaction() as conn:
            cur = conn.execute(sql, tuple(params))
            return cur.rowcount > 0

    def get_by_id(self, history_id: int) -> CommandHistoryEntry | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM command_history WHERE id = ?",
                (history_id,),
            ).fetchone()
        return self._row_to_model(row) if row is not None else None

    def list_recent(
        self,
        limit: int = 50,
        *,
        status: str | None = None,
        search: str | None = None,
    ) -> list[CommandHistoryEntry]:
        safe_limit = max(1, min(int(limit), 1000))
        clauses: list[str] = []
        params: list[Any] = []

        if status:
            clauses.append("status = ?")
            params.append(status)
        if search:
            like_term = f"%{search.strip()}%"
            clauses.append(
                "(raw_input LIKE ? OR COALESCE(transcript, '') LIKE ? OR assistant_response LIKE ?)"
            )
            params.extend([like_term, like_term, like_term])

        sql = "SELECT * FROM command_history"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(safe_limit)

        with self._db.transaction() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [self._row_to_model(row) for row in rows]

    def list_recent_summaries(
        self,
        limit: int = 50,
        *,
        offset: int = 0,
        status: str | None = None,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        """Retorna projeção leve do histórico sem carregar respostas ou métricas completas."""
        safe_limit = max(1, min(int(limit), 1000))
        safe_offset = max(0, int(offset))
        clauses: list[str] = []
        params: list[Any] = []

        if status:
            clauses.append("status = ?")
            params.append(status)
        if search:
            like_term = f"%{search.strip()}%"
            clauses.append(
                "(raw_input LIKE ? OR COALESCE(transcript, '') LIKE ? OR assistant_response LIKE ?)"
            )
            params.extend([like_term, like_term, like_term])

        sql = (
            "SELECT id, created_at, source, "
            "SUBSTR(COALESCE(raw_input, ''), 1, 200) AS raw_input, "
            "SUBSTR(COALESCE(transcript, ''), 1, 200) AS transcript, "
            "actions_json, status, confirmation_state, "
            "SUBSTR(COALESCE(error_message, ''), 1, 200) AS error_message, "
            "duration_ms FROM command_history"
        )
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.extend([safe_limit, safe_offset])

        with self._db.transaction() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()

        results: list[dict[str, Any]] = []
        for row in rows:
            actions_raw = row["actions_json"]
            action_names = ""
            if actions_raw:
                try:
                    parsed = json.loads(actions_raw)
                    if isinstance(parsed, list):
                        action_names = ", ".join(
                            str(a.get("name", ""))
                            for a in parsed
                            if isinstance(a, dict) and a.get("name")
                        )
                except (TypeError, ValueError):
                    action_names = ""
            results.append(
                {
                    "id": int(row["id"]),
                    "created_at": str(row["created_at"] or ""),
                    "source": str(row["source"] or ""),
                    "preview": str(row["raw_input"] or row["transcript"] or "").replace("\n", " "),
                    "actions": action_names or "—",
                    "status": str(row["status"] or ""),
                    "confirmation_state": str(row["confirmation_state"] or ""),
                    "error_message": str(row["error_message"] or "").replace("\n", " "),
                    "duration_ms": int(row["duration_ms"] or 0),
                }
            )
        return results


class MemoriesRepo:
    """Repositório de memórias de longo prazo explícitas no cofre."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> MemoryEntry:
        cat = str(row["category"] or "fato")
        if cat not in {"preferencia", "projeto", "fato", "outro"}:
            cat = "outro"
        return MemoryEntry(
            id=int(row["id"]),
            category=cat,  # type: ignore[arg-type]
            title=str(row["title"] or ""),
            content=str(row["content"] or ""),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
        )

    def add(self, entry: MemoryEntry) -> MemoryEntry:
        now = _utc_now_iso()
        created_at = entry.created_at or now
        title = " ".join((entry.title or "").split()).strip()
        content = (entry.content or "").strip()
        category = entry.category if entry.category in {"preferencia", "projeto", "fato", "outro"} else "fato"
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO long_term_memories (category, title, content, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (category, title, content, created_at, now),
            )
            row = conn.execute(
                "SELECT * FROM long_term_memories WHERE id = ?",
                (int(cur.lastrowid),),
            ).fetchone()
            assert row is not None
            return self._row_to_model(row)

    def list_all(self, *, limit: int | None = None) -> list[MemoryEntry]:
        sql = "SELECT * FROM long_term_memories ORDER BY updated_at DESC, id DESC"
        params: tuple[Any, ...] = ()
        if limit is not None:
            sql += " LIMIT ?"
            params = (max(1, int(limit)),)
        with self._db.transaction() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_model(r) for r in rows]

    def search(self, query: str, *, limit: int = 20) -> list[MemoryEntry]:
        clean = (query or "").strip()
        if not clean:
            return self.list_all(limit=limit)
        like = f"%{clean}%"
        with self._db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM long_term_memories
                WHERE title LIKE ? OR content LIKE ? OR category LIKE ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (like, like, like, max(1, int(limit))),
            ).fetchall()
        return [self._row_to_model(r) for r in rows]

    def update(self, entry: MemoryEntry) -> MemoryEntry | None:
        if entry.id is None:
            return None
        now = _utc_now_iso()
        title = " ".join((entry.title or "").split()).strip()
        content = (entry.content or "").strip()
        category = entry.category if entry.category in {"preferencia", "projeto", "fato", "outro"} else "fato"
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE long_term_memories
                SET category = ?, title = ?, content = ?, updated_at = ?
                WHERE id = ?
                """,
                (category, title, content, now, int(entry.id)),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM long_term_memories WHERE id = ?",
                (int(entry.id),),
            ).fetchone()
            return self._row_to_model(row) if row is not None else None

    def delete(self, memory_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM long_term_memories WHERE id = ?", (int(memory_id),))
            return cur.rowcount > 0

    def delete_many(self, ids: list[int]) -> int:
        clean_ids = [int(i) for i in ids if i is not None]
        if not clean_ids:
            return 0
        placeholders = ",".join("?" for _ in clean_ids)
        with self._db.transaction() as conn:
            cur = conn.execute(
                f"DELETE FROM long_term_memories WHERE id IN ({placeholders})",
                tuple(clean_ids),
            )
            return int(cur.rowcount or 0)


class FocusRepo:
    """Repositório de sessões e estatísticas locais do Modo Foco."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> FocusSessionRecord:
        return FocusSessionRecord(
            id=int(row["id"]),
            goal=str(row["goal"]),
            planned_minutes=int(row["planned_minutes"]),
            started_at=str(row["started_at"]),
            ended_at=str(row["ended_at"]),
            focused_seconds=float(row["focused_seconds"]),
            distracted_seconds=float(row["distracted_seconds"]),
            distraction_count=int(row["distraction_count"]),
            completed=bool(row["completed"]),
        )

    def record_session(self, session: FocusSessionRecord) -> int:
        now = _utc_now_iso()
        started_at = session.started_at or now
        ended_at = session.ended_at or now
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO focus_sessions (
                    goal, planned_minutes, started_at, ended_at,
                    focused_seconds, distracted_seconds, distraction_count, completed
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session.goal.strip(),
                    int(session.planned_minutes),
                    started_at,
                    ended_at,
                    float(max(0.0, session.focused_seconds)),
                    float(max(0.0, session.distracted_seconds)),
                    int(max(0, session.distraction_count)),
                    1 if session.completed else 0,
                ),
            )
            return int(cur.lastrowid)

    def list_recent(self, days: int = 7) -> list[FocusSessionRecord]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))).isoformat()
        with self._db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM focus_sessions
                WHERE started_at >= ?
                ORDER BY started_at DESC, id DESC
                """,
                (cutoff,),
            ).fetchall()
        return [self._row_to_model(r) for r in rows]

    def get_summary(self, days: int = 7) -> dict[str, Any]:
        sessions = self.list_recent(days=days)
        focused = sum(s.focused_seconds for s in sessions)
        distracted = sum(s.distracted_seconds for s in sessions)
        distractions = sum(s.distraction_count for s in sessions)
        completed = sum(1 for s in sessions if s.completed)
        return {
            "days": max(1, int(days)),
            "session_count": len(sessions),
            "completed_count": completed,
            "focused_seconds": round(focused, 1),
            "distracted_seconds": round(distracted, 1),
            "focused_minutes": round(focused / 60.0, 1),
            "distracted_minutes": round(distracted / 60.0, 1),
            "distraction_count": distractions,
        }


class RemindersRepo:
    """Repositório de alarmes, temporizadores e lembretes locais."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> ReminderEntry:
        return ReminderEntry(
            id=int(row["id"]),
            kind=str(row["kind"]),  # type: ignore[arg-type]
            title=str(row["title"]),
            trigger_at=str(row["trigger_at"]),
            created_at=str(row["created_at"]),
            status=str(row["status"]),  # type: ignore[arg-type]
            snooze_count=int(row["snooze_count"]),
        )

    def create(self, entry: ReminderEntry) -> ReminderEntry:
        now = _utc_now_iso()
        created_at = entry.created_at or now
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO reminders (kind, title, trigger_at, created_at, status, snooze_count)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.kind,
                    entry.title.strip(),
                    entry.trigger_at.strip(),
                    created_at,
                    entry.status,
                    int(max(0, entry.snooze_count)),
                ),
            )
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ?",
                (int(cur.lastrowid),),
            ).fetchone()
            assert row is not None
            return self._row_to_model(row)

    def get_by_id(self, reminder_id: int) -> ReminderEntry | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ?",
                (int(reminder_id),),
            ).fetchone()
            return self._row_to_model(row) if row is not None else None

    def list_pending(self) -> list[ReminderEntry]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM reminders
                WHERE status = 'pending'
                ORDER BY trigger_at ASC, id ASC
                """
            ).fetchall()
            return [self._row_to_model(r) for r in rows]

    def list_missed(self) -> list[ReminderEntry]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM reminders
                WHERE status = 'missed'
                ORDER BY trigger_at DESC, id DESC
                """
            ).fetchall()
            return [self._row_to_model(r) for r in rows]

    def mark_fired(self, reminder_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "UPDATE reminders SET status = 'fired' WHERE id = ? AND status = 'pending'",
                (int(reminder_id),),
            )
            return cur.rowcount > 0

    def mark_missed(self, reminder_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "UPDATE reminders SET status = 'missed' WHERE id = ? AND status = 'pending'",
                (int(reminder_id),),
            )
            return cur.rowcount > 0

    def cancel(self, reminder_id: int) -> bool:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "UPDATE reminders SET status = 'cancelled' WHERE id = ? AND status IN ('pending', 'missed')",
                (int(reminder_id),),
            )
            return cur.rowcount > 0

    def reschedule(self, reminder_id: int, new_trigger_at: str) -> ReminderEntry | None:
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE reminders
                SET trigger_at = ?, status = 'pending', snooze_count = snooze_count + 1
                WHERE id = ?
                """,
                (new_trigger_at.strip(), int(reminder_id)),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ?",
                (int(reminder_id),),
            ).fetchone()
            return self._row_to_model(row) if row is not None else None
