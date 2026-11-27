"""Thin FastAPI presentation/demo layer wrapping SessionRepository.

Swagger UI is served at `/docs` for interactive live demonstrations.
NOTE: Benchmarks MUST NOT call this HTTP layer; `src/benchmark.py` imports
`SessionRepository` directly to avoid HTTP overhead contaminating latency metrics.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Body, Depends, FastAPI, HTTPException, Request, status

from src.config import Settings, get_settings
from src.models import (
    DeleteSessionResponse,
    HealthResponse,
    LogoutAllResponse,
    SessionCreateRequest,
    SessionRecord,
    SessionRefreshRequest,
    SessionRefreshResponse,
    UserSessionsResponse,
)
from src.repository import SessionRepository


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage a single shared Couchbase connection across the FastAPI app lifecycle."""
    settings = get_settings()
    repo = SessionRepository(settings).connect()
    app.state.repo = repo
    app.state.settings = settings
    try:
        yield
    finally:
        repo.close()


app = FastAPI(
    title="Social Media Session Storage API (Couchbase KV)",
    description=(
        "NoSQL Key-Value half of the Databases for Big Data lab project. "
        "Backed exclusively by Couchbase Data (KV) operations — zero N1QL queries or secondary indexes."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


def get_repo(request: Request) -> SessionRepository:
    """FastAPI dependency providing the shared SessionRepository."""
    return request.app.state.repo


def get_app_settings(request: Request) -> Settings:
    """FastAPI dependency providing app settings."""
    return request.app.state.settings


@app.get("/health", response_model=HealthResponse, tags=["System"])
def health(
    repo: SessionRepository = Depends(get_repo),
    settings: Settings = Depends(get_app_settings),
) -> HealthResponse:
    """Check Couchbase KV bucket connectivity."""
    if not repo.is_healthy():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Couchbase KV service is unreachable.",
        )
    return HealthResponse(status="ok", bucket=settings.couchbase_bucket)


@app.post(
    "/sessions",
    response_model=SessionRecord,
    status_code=status.HTTP_201_CREATED,
    tags=["Sessions"],
)
def create_session(
    payload: SessionCreateRequest,
    repo: SessionRepository = Depends(get_repo),
    settings: Settings = Depends(get_app_settings),
) -> SessionRecord:
    """Create a new user session with native Couchbase TTL and register it in `user_sessions:<user_id>`."""
    ttl = payload.ttl_seconds or settings.default_session_ttl
    record = SessionRecord.new(
        user_id=payload.user_id,
        ip_address=payload.ip_address,
        device=payload.device,
        ttl_seconds=ttl,
    )
    return repo.create_session(record, ttl_seconds=ttl)


@app.get("/sessions/{session_id}", response_model=SessionRecord, tags=["Sessions"])
def get_session(
    session_id: str,
    repo: SessionRepository = Depends(get_repo),
) -> SessionRecord:
    """Validate and fetch a session by primary key (`session:<session_id>`)."""
    session = repo.get_session(session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found or expired.",
        )
    return session


@app.patch(
    "/sessions/{session_id}/refresh",
    response_model=SessionRefreshResponse,
    tags=["Sessions"],
)
def refresh_session(
    session_id: str,
    payload: SessionRefreshRequest | None = Body(default=None),
    repo: SessionRepository = Depends(get_repo),
) -> SessionRefreshResponse:
    """Reset native TTL and update `last_active`/`expires_at` in one Sub-Document KV round-trip."""
    ttl = payload.ttl_seconds if payload is not None else None
    refreshed = repo.refresh_session(session_id, ttl_seconds=ttl)
    if refreshed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found or expired.",
        )
    return refreshed


@app.delete(
    "/sessions/{session_id}",
    response_model=DeleteSessionResponse,
    tags=["Sessions"],
)
def delete_session(
    session_id: str,
    repo: SessionRepository = Depends(get_repo),
) -> DeleteSessionResponse:
    """Log out a single session and remove it from the user's secondary KV session list."""
    deleted = repo.delete_session(session_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found or already expired.",
        )
    return DeleteSessionResponse(session_id=session_id, deleted=True)


@app.get(
    "/users/{user_id}/sessions",
    response_model=UserSessionsResponse,
    tags=["User Sessions"],
)
def get_user_sessions(
    user_id: int,
    repo: SessionRepository = Depends(get_repo),
) -> UserSessionsResponse:
    """List all active sessions for a user via secondary KV key `user_sessions:<user_id>`."""
    sessions = repo.get_user_sessions(user_id)
    return UserSessionsResponse(
        user_id=user_id,
        active_count=len(sessions),
        sessions=sessions,
    )


@app.delete(
    "/users/{user_id}/sessions",
    response_model=LogoutAllResponse,
    tags=["User Sessions"],
)
def logout_all_devices(
    user_id: int,
    repo: SessionRepository = Depends(get_repo),
) -> LogoutAllResponse:
    """Revoke every active session for a user ('Logout All Devices') using pure KV operations."""
    revoked = repo.logout_all_devices(user_id)
    return LogoutAllResponse(
        user_id=user_id,
        revoked_count=len(revoked),
        revoked_session_ids=revoked,
    )
