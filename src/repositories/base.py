"""Shared repository contract implemented by both Couchbase KV and PostgreSQL backends."""

from __future__ import annotations

from typing import Protocol, Self, runtime_checkable

from src.models import SessionRecord, SessionRefreshResponse


@runtime_checkable
class SessionRepositoryProtocol(Protocol):
    """Common interface consumed by both the shared FastAPI app and benchmark harness."""

    def connect(self) -> Self:
        """Open a connection to the underlying database."""
        ...

    def close(self) -> None:
        """Close the database connection and release resources."""
        ...

    def __enter__(self) -> Self:
        ...

    def __exit__(self, exc_type, exc, tb) -> None:
        ...

    def is_healthy(self) -> bool:
        """Return True if the database is reachable and ready for queries."""
        ...

    def create_session(
        self,
        session: SessionRecord,
        ttl_seconds: int | None = None,
    ) -> SessionRecord:
        """Persist a single active session record."""
        ...

    def bulk_create_sessions(
        self,
        sessions: list[SessionRecord],
        ttl_seconds: int | None = None,
        chunk_size: int | None = None,
    ) -> int:
        """Bulk-insert `sessions` in batches of `chunk_size` (default 500) and return count inserted."""
        ...

    def get_session(self, session_id: str) -> SessionRecord | None:
        """Point read / auth validation for an active, non-expired session."""
        ...

    def refresh_session(
        self,
        session_id: str,
        ttl_seconds: int | None = None,
    ) -> SessionRefreshResponse | None:
        """Update `last_active` and `expires_at` (and native TTL on KV) for an active session."""
        ...

    def delete_session(self, session_id: str) -> bool:
        """Revoke a single session ('Single Logout'). Returns True if a session was deleted."""
        ...

    def get_user_sessions(self, user_id: int) -> list[SessionRecord]:
        """Return all active, non-expired sessions belonging to `user_id`."""
        ...

    def logout_all_devices(self, user_id: int) -> list[str]:
        """Revoke every active session for `user_id` and return the revoked session IDs."""
        ...

    def flush_all(self) -> None:
        """Wipe all session data cleanly before each benchmark scale."""
        ...
