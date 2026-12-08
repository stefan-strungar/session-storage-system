"""Shared FastAPI presentation/demo layer wrapping both Couchbase KV and PostgreSQL.

Swagger UI is served at `/docs` with side-by-side route groups:
  - `/nosql/*` -> Couchbase KV (pure Key-Value engine)
  - `/sql/*`   -> PostgreSQL 16 (relational SQL engine)

NOTE: Benchmarks MUST NOT call this HTTP layer; `src/benchmark.py` imports and invokes
the repository classes directly to avoid HTTP overhead contaminating latency metrics.
"""

from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse

from src.config import Settings, get_settings
from src.models import (
    CombinedHealthResponse,
    DeleteSessionResponse,
    HealthResponse,
    LogoutAllResponse,
    SessionCreateRequest,
    SessionRecord,
    SessionRefreshRequest,
    SessionRefreshResponse,
    UserSessionsResponse,
)
from src.repositories import (
    CouchbaseSessionRepository,
    PostgresSessionRepository,
    SessionRepositoryProtocol,
)

EngineKey = Literal["nosql", "sql"]


def _try_connect(repo: SessionRepositoryProtocol) -> tuple[bool, str | None]:
    """Attempt a quick startup connection without blocking if one DB is offline."""
    try:
        if isinstance(repo, CouchbaseSessionRepository):
            repo.connect(timeout_seconds=2.0)
        else:
            repo.connect()
        return True, None
    except NotImplementedError as exc:
        return False, f"not_implemented: {exc}"
    except Exception as exc:
        return False, str(exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage shared Couchbase KV and PostgreSQL repository instances cleanly."""
    settings = get_settings()
    nosql_repo = CouchbaseSessionRepository(settings)
    sql_repo = PostgresSessionRepository(settings)

    _try_connect(nosql_repo)
    _try_connect(sql_repo)

    app.state.settings = settings
    app.state.repos = {
        "nosql": nosql_repo,
        "sql": sql_repo,
    }
    try:
        yield
    finally:
        for repo in app.state.repos.values():
            try:
                repo.close()
            except Exception:
                pass


app = FastAPI(
    title="Social Media Session Storage API (Couchbase KV vs. PostgreSQL)",
    description=(
        "Unified FastAPI demo for the Databases for Big Data lab project. "
        "Compare pure Key-Value storage (`/nosql/*`, Couchbase Data-only) and "
        "relational SQL storage (`/sql/*`, PostgreSQL 16) side-by-side in one Swagger UI."
    ),
    version="2.0.0",
    lifespan=lifespan,
)


@app.exception_handler(NotImplementedError)
async def not_implemented_handler(
    _request: Request, exc: NotImplementedError
) -> JSONResponse:
    """Return a clean HTTP 501 when an unimplemented repository method is called."""
    return JSONResponse(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        content={"detail": str(exc)},
    )


def get_app_settings(request: Request) -> Settings:
    """FastAPI dependency providing application settings."""
    return request.app.state.settings


SettingsDep = Annotated[Settings, Depends(get_app_settings)]


def _make_repo_dependency(engine_key: EngineKey, engine_label: str):
    """Build a FastAPI dependency that resolves and lazily connects the requested repo."""

    def _get_repo(request: Request) -> SessionRepositoryProtocol:
        repo: SessionRepositoryProtocol = request.app.state.repos[engine_key]
        try:
            repo.connect()
        except NotImplementedError:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"{engine_label} backend is unreachable: {exc}",
            ) from exc
        return repo

    return _get_repo


def _check_engine_health(
    repo: SessionRepositoryProtocol,
    *,
    engine_label: str,
    storage_name: str,
) -> HealthResponse:
    """Check health of a single repository without raising on NotImplementedError."""
    try:
        healthy = repo.is_healthy()
        return HealthResponse(
            status="ok" if healthy else "unavailable",
            engine=engine_label,
            storage=storage_name,
        )
    except NotImplementedError:
        return HealthResponse(
            status="not_implemented",
            engine=engine_label,
            storage=storage_name,
        )
    except Exception:
        return HealthResponse(
            status="unavailable",
            engine=engine_label,
            storage=storage_name,
        )


def create_session_router(
    *,
    prefix: str,
    tag: str,
    engine_key: EngineKey,
    engine_label: str,
    storage_attr: str,
) -> APIRouter:
    """Create the standardized 7-endpoint session router for either NoSQL or SQL."""
    router = APIRouter(prefix=prefix, tags=[tag])
    get_repo = _make_repo_dependency(engine_key, engine_label)

    @router.get("/health", response_model=HealthResponse)
    def engine_health(
        request: Request,
        settings: SettingsDep,
    ) -> HealthResponse:
        """Check connectivity to this storage engine."""
        repo: SessionRepositoryProtocol = request.app.state.repos[engine_key]
        storage_name = getattr(settings, storage_attr)
        res = _check_engine_health(
            repo, engine_label=engine_label, storage_name=storage_name
        )
        if res.status == "not_implemented":
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail=f"{engine_label} repository is not implemented yet.",
            )
        if res.status != "ok":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"{engine_label} backend is unreachable.",
            )
        return res

    @router.post(
        "/sessions",
        response_model=SessionRecord,
        status_code=status.HTTP_201_CREATED,
    )
    def create_session(
        payload: SessionCreateRequest,
        repo: Annotated[SessionRepositoryProtocol, Depends(get_repo)],
        settings: SettingsDep,
    ) -> SessionRecord:
        """Create a new user session."""
        ttl = payload.ttl_seconds or settings.default_session_ttl
        record = SessionRecord.new(
            user_id=payload.user_id,
            ip_address=payload.ip_address,
            device=payload.device,
            ttl_seconds=ttl,
        )
        return repo.create_session(record, ttl_seconds=ttl)

    @router.get("/sessions/{session_id}", response_model=SessionRecord)
    def get_session(
        session_id: str,
        repo: Annotated[SessionRepositoryProtocol, Depends(get_repo)],
    ) -> SessionRecord:
        """Validate and fetch an active, non-expired session."""
        session = repo.get_session(session_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session '{session_id}' not found or expired.",
            )
        return session

    @router.patch(
        "/sessions/{session_id}/refresh", response_model=SessionRefreshResponse
    )
    def refresh_session(
        session_id: str,
        repo: Annotated[SessionRepositoryProtocol, Depends(get_repo)],
        payload: Annotated[SessionRefreshRequest | None, Body()] = None,
    ) -> SessionRefreshResponse:
        """Refresh `last_active`, `expires_at`, and session TTL."""
        ttl = payload.ttl_seconds if payload is not None else None
        refreshed = repo.refresh_session(session_id, ttl_seconds=ttl)
        if refreshed is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session '{session_id}' not found or expired.",
            )
        return refreshed

    @router.delete("/sessions/{session_id}", response_model=DeleteSessionResponse)
    def delete_session(
        session_id: str,
        repo: Annotated[SessionRepositoryProtocol, Depends(get_repo)],
    ) -> DeleteSessionResponse:
        """Revoke a single session ('Single Logout')."""
        deleted = repo.delete_session(session_id)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session '{session_id}' not found or already expired.",
            )
        return DeleteSessionResponse(session_id=session_id, deleted=True)

    @router.get("/users/{user_id}/sessions", response_model=UserSessionsResponse)
    def get_user_sessions(
        user_id: int,
        repo: Annotated[SessionRepositoryProtocol, Depends(get_repo)],
    ) -> UserSessionsResponse:
        """List all active sessions belonging to `user_id`."""
        sessions = repo.get_user_sessions(user_id)
        return UserSessionsResponse(
            user_id=user_id,
            active_count=len(sessions),
            sessions=sessions,
        )

    @router.delete("/users/{user_id}/sessions", response_model=LogoutAllResponse)
    def logout_all_devices(
        user_id: int,
        repo: Annotated[SessionRepositoryProtocol, Depends(get_repo)],
    ) -> LogoutAllResponse:
        """Revoke every active session for `user_id` ('Logout All Devices')."""
        revoked = repo.logout_all_devices(user_id)
        return LogoutAllResponse(
            user_id=user_id,
            revoked_count=len(revoked),
            revoked_session_ids=revoked,
        )

    return router


@app.get("/health", response_model=CombinedHealthResponse, tags=["System"])
def combined_health(
    request: Request,
    settings: SettingsDep,
) -> CombinedHealthResponse:
    """Report health status for both Couchbase KV (NoSQL) and PostgreSQL (SQL)."""
    nosql_health = _check_engine_health(
        request.app.state.repos["nosql"],
        engine_label="couchbase-kv",
        storage_name=settings.couchbase_bucket,
    )
    sql_health = _check_engine_health(
        request.app.state.repos["sql"],
        engine_label="postgresql-16",
        storage_name=settings.postgres_db,
    )
    overall = (
        "ok"
        if (nosql_health.status == "ok" and sql_health.status == "ok")
        else "degraded"
    )
    return CombinedHealthResponse(status=overall, nosql=nosql_health, sql=sql_health)


app.include_router(
    create_session_router(
        prefix="/nosql",
        tag="NoSQL — Couchbase KV",
        engine_key="nosql",
        engine_label="couchbase-kv",
        storage_attr="couchbase_bucket",
    )
)
app.include_router(
    create_session_router(
        prefix="/sql",
        tag="SQL — PostgreSQL",
        engine_key="sql",
        engine_label="postgresql-16",
        storage_attr="postgres_db",
    )
)
