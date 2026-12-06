"""Session storage repositories (Couchbase KV + PostgreSQL)."""

from src.repositories.base import SessionRepositoryProtocol
from src.repositories.couchbase_repo import (
    CouchbaseSessionRepository,
    session_key,
    user_sessions_key,
)
from src.repositories.postgres_repo import PostgresSessionRepository

# Backwards-compatible alias for existing NoSQL imports
SessionRepository = CouchbaseSessionRepository

__all__ = [
    "SessionRepositoryProtocol",
    "CouchbaseSessionRepository",
    "PostgresSessionRepository",
    "SessionRepository",
    "session_key",
    "user_sessions_key",
]
