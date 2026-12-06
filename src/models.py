"""Pydantic v2 models matching the parity schema shared with the SQL implementation."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pydantic import BaseModel, Field


def format_utc_iso(dt: datetime) -> str:
    """Format a timezone-aware UTC datetime as an ISO-8601 string with Z suffix."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SessionRecord(BaseModel):
    """Primary JSON payload stored under key `session:<session_id>`."""

    session_id: str = Field(..., description="UUIDv4 session identifier")
    user_id: int = Field(..., ge=1, description="Numeric user identifier")
    ip_address: str = Field(..., description="Client IP address")
    device: str = Field(..., description="Client device / browser label")
    created_at: str = Field(..., description="Creation timestamp in UTC ISO-8601 format")
    last_active: str = Field(..., description="Last activity timestamp in UTC ISO-8601 format")
    expires_at: str = Field(..., description="Expiration timestamp in UTC ISO-8601 format")
    is_active: bool = Field(default=True, description="Whether the session is active")

    @classmethod
    def new(
        cls,
        *,
        user_id: int,
        ip_address: str,
        device: str,
        ttl_seconds: int = 1800,
        session_id: str | None = None,
        now: datetime | None = None,
    ) -> "SessionRecord":
        """Construct a new SessionRecord with consistent UTC timestamps."""
        ts = now or datetime.now(timezone.utc)
        created_str = format_utc_iso(ts)
        expires_str = format_utc_iso(ts + timedelta(seconds=ttl_seconds))
        return cls(
            session_id=session_id or str(uuid4()),
            user_id=user_id,
            ip_address=ip_address,
            device=device,
            created_at=created_str,
            last_active=created_str,
            expires_at=expires_str,
            is_active=True,
        )


class SessionCreateRequest(BaseModel):
    """Request body for POST /sessions."""

    user_id: int = Field(..., ge=1, examples=[42])
    ip_address: str = Field(..., examples=["192.168.1.10"])
    device: str = Field(..., examples=["Android / Chrome"])
    ttl_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Optional custom TTL in seconds (defaults to DEFAULT_SESSION_TTL)",
        examples=[1800],
    )


class SessionRefreshRequest(BaseModel):
    """Optional request body for PATCH /sessions/{session_id}/refresh."""

    ttl_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Optional new TTL in seconds (defaults to DEFAULT_SESSION_TTL)",
        examples=[1800],
    )


class SessionRefreshResponse(BaseModel):
    """Response returned after refreshing a session's TTL and activity timestamps."""

    session_id: str
    last_active: str
    expires_at: str
    ttl_seconds: int


class DeleteSessionResponse(BaseModel):
    """Response returned after deleting a single session."""

    session_id: str
    deleted: bool


class UserSessionsResponse(BaseModel):
    """Response returned for GET /users/{user_id}/sessions."""

    user_id: int
    active_count: int
    sessions: list[SessionRecord]


class LogoutAllResponse(BaseModel):
    """Response returned for DELETE /users/{user_id}/sessions."""

    user_id: int
    revoked_count: int
    revoked_session_ids: list[str]


class HealthResponse(BaseModel):
    """Response returned for GET /{engine}/health."""

    status: str
    engine: str
    storage: str


class CombinedHealthResponse(BaseModel):
    """Response returned for top-level GET /health covering both engines."""

    status: str
    nosql: HealthResponse
    sql: HealthResponse
