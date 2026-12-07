"""PostgreSQL (SQL) repository skeleton for Social Media Session Storage.

SQL TEAMMATE IMPLEMENTATION FILE:
  Implement the methods below using `psycopg` (v3, already installed in pyproject.toml)
  against the `sessions` table defined in `scripts/init-postgres.sql`.
  See `SQL_TEAMMATE_CONTRACT.md` for exact query semantics, index modes, and durability notes.

Once implemented, this class plugs automatically into:
  - Shared FastAPI demo server (`src/api.py` -> `/sql/*` routes in Swagger `/docs`)
  - Shared benchmark harness (`uv run python -m src.benchmark --engine sql`)
  - Automatic comparison chart generator (`uv run python -m src.plot_results`)
"""

from __future__ import annotations

import psycopg

from src.config import Settings, get_settings
from src.models import SessionRecord, SessionRefreshResponse, format_utc_iso


class PostgresSessionRepository:
    """Relational SQL repository backed by PostgreSQL 16 (`psycopg` v3)."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        indexed: bool = True,
        synchronous_commit: bool = True,
    ) -> None:
        self.settings = settings or get_settings()
        self.indexed = indexed
        self.synchronous_commit = synchronous_commit
        self._conn = None

    def connect(self) -> "PostgresSessionRepository":
        """Open a psycopg connection using `self.settings.postgres_dsn` and configure durability."""
        self._conn = psycopg.connect(self.settings.postgres_dsn)
        if not self.synchronous_commit:
            with self._conn.cursor() as cur:
                cur.execute("SET synchronous_commit = off")
            self._conn.commit()
        return self

    def close(self) -> None:
        """Close the active PostgreSQL connection if open."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "PostgresSessionRepository":
        return self.connect()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def is_healthy(self) -> bool:
        """Execute a lightweight `SELECT 1` check to confirm PostgreSQL connectivity."""
        if self._conn is None:
            return False
        try:
            with self._conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
            self._conn.commit()
            return True
        except Exception:
            return False

    def setup_schema(self, *, indexed: bool | None = None) -> None:
        """Ensure the `sessions` table exists and secondary indexes match `indexed`."""
        use_indexed = self.indexed if indexed is None else indexed
        with self._conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id  UUID PRIMARY KEY,
                    user_id     INTEGER NOT NULL CHECK (user_id >= 1),
                    ip_address  VARCHAR(45) NOT NULL,
                    device      VARCHAR(100) NOT NULL,
                    created_at  TIMESTAMPTZ NOT NULL,
                    last_active TIMESTAMPTZ NOT NULL,
                    expires_at  TIMESTAMPTZ NOT NULL,
                    is_active   BOOLEAN NOT NULL DEFAULT TRUE
                );
                """
            )
            if use_indexed:
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions (user_id);"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions (expires_at);"
                )
            else:
                cur.execute(
                    "DROP INDEX IF EXISTS idx_sessions_user_id, idx_sessions_expires_at;"
                )
        self._conn.commit()

    @staticmethod
    def _session_params(session: SessionRecord) -> tuple:
        """Extract the 8 column values in table-insert order."""
        return (
            session.session_id,
            session.user_id,
            session.ip_address,
            session.device,
            session.created_at,
            session.last_active,
            session.expires_at,
            session.is_active,
        )

    def create_session(
        self,
        session: SessionRecord,
        ttl_seconds: int | None = None,
    ) -> SessionRecord:
        """Insert a single session row into `sessions` and commit."""
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sessions (
                    session_id, user_id, ip_address, device,
                    created_at, last_active, expires_at, is_active
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
                """,
                self._session_params(session),
            )
        self._conn.commit()
        return session

    def bulk_create_sessions(
        self,
        sessions: list[SessionRecord],
        ttl_seconds: int | None = None,
        chunk_size: int | None = None,
    ) -> int:
        """Bulk-insert `sessions` in batches of `chunk_size` (default 500) using batched INSERT."""
        if not sessions:
            return 0
        batch_size = chunk_size or self.settings.bulk_chunk_size
        row_placeholder = "(%s, %s, %s, %s, %s, %s, %s, %s)"
        with self._conn.cursor() as cur:
            for start in range(0, len(sessions), batch_size):
                batch = sessions[start : start + batch_size]
                placeholders = ", ".join([row_placeholder] * len(batch))
                params = [val for s in batch for val in self._session_params(s)]
                cur.execute(
                    f"""
                    INSERT INTO sessions (
                        session_id, user_id, ip_address, device,
                        created_at, last_active, expires_at, is_active
                    )
                    VALUES {placeholders};
                    """,
                    params,
                )
                self._conn.commit()
        return len(sessions)

    @staticmethod
    def _row_to_session(row: tuple) -> SessionRecord:
        """Convert a database row tuple into a `SessionRecord`."""
        return SessionRecord(
            session_id=str(row[0]),
            user_id=row[1],
            ip_address=row[2],
            device=row[3],
            created_at=format_utc_iso(row[4]),
            last_active=format_utc_iso(row[5]),
            expires_at=format_utc_iso(row[6]),
            is_active=row[7],
        )

    def get_session(self, session_id: str) -> SessionRecord | None:
        """Point read / auth validation."""
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT session_id, user_id, ip_address, device,
                       created_at, last_active, expires_at, is_active
                FROM sessions
                WHERE session_id = %s AND is_active = TRUE AND expires_at > NOW();
                """,
                (session_id,),
            )
            row = cur.fetchone()
        self._conn.commit()
        return self._row_to_session(row) if row is not None else None

    def refresh_session(
        self,
        session_id: str,
        ttl_seconds: int | None = None,
    ) -> SessionRefreshResponse | None:
        """Update `last_active` and `expires_at` for an active session and commit."""
        ttl = ttl_seconds if ttl_seconds is not None else self.settings.default_session_ttl
        with self._conn.cursor() as cur:
            cur.execute(
                """
                UPDATE sessions
                SET last_active = NOW(),
                    expires_at = NOW() + (%s * INTERVAL '1 second')
                WHERE session_id = %s AND is_active = TRUE AND expires_at > NOW()
                RETURNING last_active, expires_at;
                """,
                (ttl, session_id),
            )
            row = cur.fetchone()
        self._conn.commit()
        if row is None:
            return None
        return SessionRefreshResponse(
            session_id=session_id,
            last_active=format_utc_iso(row[0]),
            expires_at=format_utc_iso(row[1]),
            ttl_seconds=ttl,
        )

    def delete_session(self, session_id: str) -> bool:
        """Single-device logout (`DELETE FROM sessions WHERE session_id = %s`) and commit."""
        with self._conn.cursor() as cur:
            cur.execute(
                "DELETE FROM sessions WHERE session_id = %s;",
                (session_id,),
            )
            deleted = cur.rowcount > 0
        self._conn.commit()
        return deleted

    # ------------------------------------------------------------------
    # Multi-session user operations ("Logout All Devices")
    # ------------------------------------------------------------------

    def get_user_sessions(self, user_id: int) -> list[SessionRecord]:
        """Return all active, non-expired sessions for `user_id`."""
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT session_id, user_id, ip_address, device,
                       created_at, last_active, expires_at, is_active
                FROM sessions
                WHERE user_id = %s AND is_active = TRUE AND expires_at > NOW();
                """,
                (user_id,),
            )
            rows = cur.fetchall()
        self._conn.commit()
        return [self._row_to_session(row) for row in rows]

    def logout_all_devices(self, user_id: int) -> list[str]:
        """Revoke all sessions for `user_id` and return revoked `session_id` strings."""
        with self._conn.cursor() as cur:
            cur.execute(
                "DELETE FROM sessions WHERE user_id = %s RETURNING session_id;",
                (user_id,),
            )
            rows = cur.fetchall()
        self._conn.commit()
        return [str(row[0]) for row in rows]

    # ------------------------------------------------------------------
    # Cleanup & benchmark maintenance
    # ------------------------------------------------------------------

    def purge_expired_sessions(self) -> int:
        """Optional expiry sweep: `DELETE FROM sessions WHERE expires_at <= NOW()` and commit."""
        with self._conn.cursor() as cur:
            cur.execute("DELETE FROM sessions WHERE expires_at <= NOW();")
            deleted = cur.rowcount
        self._conn.commit()
        return deleted

    def flush_all(self) -> None:
        """Cleanly reset the `sessions` table before each benchmark scale (`TRUNCATE TABLE sessions`)."""
        with self._conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE sessions;")
        self._conn.commit()
