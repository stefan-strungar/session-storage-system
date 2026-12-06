# SQL Teammate Implementation Guide (Joint Repository)

We are using a **single shared repository** so both **Couchbase KV (NoSQL)** and **PostgreSQL 16 (SQL)** share the exact same FastAPI demo server, Pydantic models, synthetic data generator, direct-driver benchmark harness, and chart plotter — and can be presented side-by-side from one laptop.

## What Is Already Wired Up For You

You do **not** need to build a separate FastAPI app, Docker Compose file, data generator, benchmark loop, or JSON exporter. Everything below is already in place:

- **Docker (`docker-compose.yml` + `scripts/init-postgres.sql`):** `postgres:16-alpine` container (`512m` memory limit, matching Couchbase's `512 MB` RAM quota) on port `5432` with automatic table/index initialization.
- **Dependencies (`pyproject.toml`):** `psycopg[binary]>=3.2.0` is already added (install with `uv sync`).
- **Config (`src/config.py` + `.env.example`):** `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, and `settings.postgres_dsn` are already configured.
- **Shared FastAPI App (`src/api.py`):** Exposes `/sql/*` routes right alongside `/nosql/*` in the same Swagger UI (`http://localhost:8000/docs`).
- **Shared Benchmark & Plotting (`src/benchmark.py`, `src/plot_results.py`):** Runs the exact same 1k / 10k / 100k protocol (`1,000` iterations, `50` warmup reads, reserved-user destructive test logic) directly against your repository class and auto-generates side-by-side comparison charts.

### Your Only Implementation File

Implement `PostgresSessionRepository` in **`src/repositories/postgres_repo.py`** conforming to `SessionRepositoryProtocol` (`src/repositories/base.py`).

---

## 1. Parity Table Schema & Index Modes

The table is pre-created on first boot by `scripts/init-postgres.sql` (matching the 8 fields of `SessionRecord` in `src/models.py`):

```sql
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

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions (user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions (expires_at);
```

### Three Benchmark Modes Built Into `src/benchmark.py`

Indexing `expires_at` disables PostgreSQL **HOT (Heap-Only Tuple)** updates whenever `session_refresh` updates `expires_at`. Implementing `setup_schema(indexed=...)` and honoring `self.synchronous_commit` automatically unlocks all three comparison runs:

| `--sql-mode` | Indexes | Durability | Output File |
| --- | --- | --- | --- |
| `indexed` *(primary)* | PK + `idx_sessions_user_id` + `idx_sessions_expires_at` | `synchronous_commit = on` | `results/sql_benchmarks.json` |
| `unindexed` *(HOT updates)* | PK only (`DROP INDEX IF EXISTS ...`) | `synchronous_commit = on` | `results/sql_benchmarks_unindexed.json` |
| `async` *(durability isolation)* | PK + both secondary indexes | `synchronous_commit = off` | `results/sql_benchmarks_async.json` |

`src/plot_results.py` automatically detects **every** `results/sql_benchmarks*.json` file and plots all of them side-by-side against Couchbase KV.

---

## 2. Method-by-Method Contract (`src/repositories/postgres_repo.py`)

Implement each method in `PostgresSessionRepository`:

| Method | Expected Behavior & SQL |
| --- | --- |
| `connect()` | Open `psycopg.connect(self.settings.postgres_dsn)` (idempotent if already connected). If `not self.synchronous_commit`, run `SET synchronous_commit = off` and commit. Return `self`. |
| `close()` | Already implemented — closes `self._conn` cleanly. |
| `is_healthy()` | Connect if needed and run `SELECT 1`; return `True` if reachable, `False` on error. |
| `setup_schema(indexed=None)` | Ensure `sessions` table exists. If `indexed` (defaulting to `self.indexed`) is `True`, create `idx_sessions_user_id` and `idx_sessions_expires_at`; if `False`, `DROP INDEX IF EXISTS idx_sessions_user_id, idx_sessions_expires_at`. Commit. |
| `create_session(session, ttl_seconds=None)` | `INSERT INTO sessions (session_id, user_id, ip_address, device, created_at, last_active, expires_at, is_active) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)` and commit. Return `session`. |
| `bulk_create_sessions(sessions, ttl_seconds=None, chunk_size=None)` | **Agreed parity method (500-row batched `INSERT`):** Insert all `sessions` in chunks of `chunk_size or self.settings.bulk_chunk_size` (`500`) using multi-row `INSERT INTO sessions (...) VALUES (...), (...)` (or `cur.executemany(...)` per 500-row chunk with 1 commit per chunk). **Do NOT use `COPY FROM STDIN`** for the primary comparison. Return `len(sessions)`. |
| `get_session(session_id)` | `SELECT session_id, user_id, ip_address, device, created_at, last_active, expires_at, is_active FROM sessions WHERE session_id = %s AND is_active = TRUE AND expires_at > NOW();` Return `SessionRecord` or `None`. |
| `refresh_session(session_id, ttl_seconds=None)` | `UPDATE sessions SET last_active = NOW(), expires_at = NOW() + (%s * INTERVAL '1 second') WHERE session_id = %s AND is_active = TRUE AND expires_at > NOW() RETURNING last_active, expires_at;` Commit per call. Return `SessionRefreshResponse` or `None` if no row updated. |
| `delete_session(session_id)` | `DELETE FROM sessions WHERE session_id = %s;` Commit per call. Return `cur.rowcount > 0`. |
| `get_user_sessions(user_id)` | `SELECT ... FROM sessions WHERE user_id = %s AND is_active = TRUE AND expires_at > NOW();` Return `list[SessionRecord]`. |
| `logout_all_devices(user_id)` | `DELETE FROM sessions WHERE user_id = %s RETURNING session_id;` Commit per call. Return `[str(row[0]) for row in rows]`. |
| `purge_expired_sessions()` | Optional expiry sweep: `DELETE FROM sessions WHERE expires_at <= NOW();` Commit and return `cur.rowcount`. Used by `benchmark.py` to contrast with Couchbase's zero-query native TTL. |
| `flush_all()` | `TRUNCATE TABLE sessions;` and commit (called before each benchmark scale). |

### Type Conversion Tip (`psycopg` v3 <-> `SessionRecord`)

`SessionRecord` (`src/models.py`) stores `session_id` as a `str` and timestamps as UTC ISO-8601 strings (`"2026-12-06T16:45:00Z"`):
- Passing ISO-8601 strings directly into PostgreSQL `TIMESTAMPTZ` parameters works out of the box in `psycopg`.
- When reading rows back, convert `UUID` -> `str(row[0])` and `datetime` -> `format_utc_iso(dt)` (import `format_utc_iso` from `src.models`).
- Remember to validate/handle invalid UUID strings in `get_session` / `refresh_session` / `delete_session` cleanly (e.g., returning `None` / `False` on `ValueError` or `psycopg.errors.InvalidTextRepresentation` so Swagger returns `404` instead of `500`).

---

## 3. Running Locally (Dev, Demo, Benchmarks, Charts)

### 1. Install dependencies & start PostgreSQL

```bash
uv sync

# While developing only the SQL side (no need to run Couchbase):
docker compose up -d postgres

# Or start BOTH Couchbase KV + PostgreSQL together for the joint demo:
docker compose up -d
```

### 2. Test live in the shared FastAPI Swagger UI (`/docs`)

```bash
uv run uvicorn src.api:app --reload --port 8000
```

Open **http://localhost:8000/docs**:
- `GET /health` shows both `nosql` and `sql` engine status.
- Test all 7 routes under **`SQL — PostgreSQL`** (`/sql/health`, `POST /sql/sessions`, `GET /sql/sessions/{session_id}`, `PATCH /sql/sessions/{session_id}/refresh`, `DELETE /sql/sessions/{session_id}`, `GET /sql/users/{user_id}/sessions`, `DELETE /sql/users/{user_id}/sessions`).
- Even if Couchbase isn't running on your machine, `/sql/*` works independently without crashing startup.

### 3. Run the Shared Benchmark Suite (Direct Driver — No HTTP)

```bash
# Quick smoke test first:
uv run python -m src.benchmark --engine sql --sql-mode indexed --scales 1000 --iterations 100

# Full SQL benchmarks (indexed, unindexed, and async WAL):
uv run python -m src.benchmark --engine sql --sql-mode all

# On the presentation laptop (runs Couchbase KV + all SQL modes on identical hardware):
uv run python -m src.benchmark --engine all --sql-mode all
```

### 4. Generate Side-by-Side Comparison Charts

```bash
uv run python -m src.plot_results
```

This automatically generates:
- `results/charts/comparison_latency_scaling.png`
- `results/charts/comparison_bulk_throughput.png`
- `results/charts/comparison_max_scale_summary.png`

---

## 4. Methodological Caveat for the Presentation / Report

Both engines are benchmarked at their **out-of-the-box defaults**:
- **PostgreSQL default (`synchronous_commit = on`):** Waits for WAL `fsync` to disk before acknowledging every committed write (strict ACID durability).
- **Couchbase default (`DurabilityLevel.NONE`):** Acknowledges writes from **RAM** and flushes asynchronously to `couchstore` on disk.

**Call this out explicitly in the presentation.** For ephemeral social-media sessions, relaxing synchronous disk durability is an intentional architectural trade-off (if a node fails, users simply re-authenticate) that buys sub-millisecond $O(1)$ latency. Running `--sql-mode async` (`synchronous_commit = off`) lets us show the exact portion of PostgreSQL latency attributable to WAL `fsync` vs. SQL/B-tree overhead.
