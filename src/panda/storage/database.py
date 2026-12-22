"""Gerenciamento de conexões SQLite (WAL), transações e migrações versionadas."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _migration_v1(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS registered_apps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            normalized_name TEXT NOT NULL,
            executable_path TEXT NOT NULL,
            launch_args_json TEXT NOT NULL DEFAULT '[]',
            aliases_json TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL DEFAULT 'manual',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_registered_apps_norm
        ON registered_apps (normalized_name)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS favorite_sites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            normalized_name TEXT NOT NULL,
            url TEXT NOT NULL,
            aliases_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_favorite_sites_norm
        ON favorite_sites (normalized_name)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS routines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            normalized_name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            trigger_phrases_json TEXT NOT NULL DEFAULT '[]',
            steps_json TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_routines_norm
        ON routines (normalized_name)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS command_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            source TEXT NOT NULL,
            raw_input TEXT NOT NULL,
            transcript TEXT,
            actions_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL,
            confirmation_state TEXT NOT NULL DEFAULT 'none',
            assistant_response TEXT NOT NULL DEFAULT '',
            error_message TEXT,
            duration_ms INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_command_history_created
        ON command_history (created_at DESC, id DESC)
        """
    )


def _migration_v2(conn: sqlite3.Connection) -> None:
    """Atualiza cofres antigos e preserva instalações com os campos já presentes."""
    existing_cols = {
        str(r[1]) for r in conn.execute("PRAGMA table_info(routines)").fetchall()
    }
    if "target_app" not in existing_cols:
        conn.execute("ALTER TABLE routines ADD COLUMN target_app TEXT DEFAULT NULL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS long_term_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL DEFAULT 'fato',
            title TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_memories_category
        ON long_term_memories (category)
        """
    )


def _migration_v3(conn: sqlite3.Connection) -> None:
    """Adiciona tabela de sessões do Modo Foco (Fase 4.1)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS focus_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            goal TEXT NOT NULL,
            planned_minutes INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT NOT NULL,
            focused_seconds REAL NOT NULL DEFAULT 0.0,
            distracted_seconds REAL NOT NULL DEFAULT 0.0,
            distraction_count INTEGER NOT NULL DEFAULT 0,
            completed INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_focus_sessions_started
        ON focus_sessions (started_at DESC, id DESC)
        """
    )


def _migration_v4(conn: sqlite3.Connection) -> None:
    """Adiciona tabela de alarmes, temporizadores e lembretes locais (Fase 4.2)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL DEFAULT 'reminder',
            title TEXT NOT NULL,
            trigger_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            snooze_count INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_reminders_status_trigger
        ON reminders (status, trigger_at ASC)
        """
    )


def _migration_v5(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(command_history)")}
    if "reasoning_json" not in columns:
        conn.execute("ALTER TABLE command_history ADD COLUMN reasoning_json TEXT NOT NULL DEFAULT '[]'")


MIGRATIONS: list[tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, _migration_v1),
    (2, _migration_v2),
    (3, _migration_v3),
    (4, _migration_v4),
    (5, _migration_v5),
]


class DatabaseManager:
    """Gerencia a conexão SQLite do Panda com modo WAL, lock reentrante e migrações."""

    def __init__(self, db_path: Path | str) -> None:
        self._is_memory = str(db_path) == ":memory:"
        self.db_path = Path(db_path) if not self._is_memory else Path(":memory:")
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def connection(self) -> sqlite3.Connection:
        """Retorna a conexão SQLite ativa, abrindo e configurando os PRAGMAs se necessário."""
        with self._lock:
            if self._conn is None:
                if not self._is_memory:
                    self.db_path.parent.mkdir(parents=True, exist_ok=True)
                target = ":memory:" if self._is_memory else str(self.db_path)
                conn = sqlite3.connect(target, check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.execute("PRAGMA busy_timeout = 5000;")
                self._conn = conn
            return self._conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Context manager transacional protegido por RLock."""
        with self._lock:
            conn = self.connection()
            nested = conn.in_transaction
            try:
                yield conn
                if not nested:
                    conn.commit()
            except BaseException:
                if not nested and conn.in_transaction:
                    conn.rollback()
                raise

    def initialize(self) -> None:
        """Aplica de forma idempotente todas as migrações pendentes."""
        with self.transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version ASC").fetchall()
            applied = {int(row["version"]) for row in rows}

            for version, migration_fn in MIGRATIONS:
                if version in applied:
                    continue
                migration_fn(conn)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, _utc_now_iso()),
                )

    def applied_migrations(self) -> list[int]:
        """Retorna a lista ordenada de versões de migração já aplicadas."""
        with self._lock:
            conn = self.connection()
            table_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
            ).fetchone()
            if table_exists is None:
                return []
            rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version ASC").fetchall()
            return [int(row["version"]) for row in rows]

    def close(self) -> None:
        """Fecha a conexão SQLite ativa."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> DatabaseManager:
        self.initialize()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()
