# Social Media Session Storage System — Couchbase KV (NoSQL) vs. PostgreSQL (SQL)

Joint repository for the **"Databases for Big Data"** university lab project, comparing **Couchbase Community Edition (Pure Key-Value)** against **PostgreSQL 16 (Relational SQL)** through a shared FastAPI demo app, shared synthetic data generator, direct-driver benchmark harness, and side-by-side chart generator.

## Architecture Highlights

- **Pure Key-Value NoSQL (`src/repositories/couchbase_repo.py`):**
  - Couchbase runs with **only the `data` service** enabled (`512 MB` RAM quota, `0` replicas, `couchstore`, `--enable-flush 1`). Zero SQL++/N1QL queries and zero secondary indexes.
  - **Primary Key (`session:<session_id>`):** Stores the 8-field session JSON payload with **native Couchbase TTL** (default `1800s`), so expired sessions vanish automatically with zero cleanup queries.
  - **Single Round-Trip Refresh:** `refresh_session()` uses Sub-Document `mutate_in` with `MutateInOptions(expiry=...)` to update `last_active` + `expires_at` and reset native TTL in one KV packet.
  - **Secondary KV Lookup (`user_sessions:<user_id>`):** JSON array of active `session_id`s per user updated atomically via Sub-Document `mutate_in` (`array_addunique` on login, CAS-protected `SD.remove` on single logout, `remove_multi` on "Logout All Devices").
- **Relational SQL (`src/repositories/postgres_repo.py`):**
  - PostgreSQL 16 (`postgres:16-alpine`, `512m` memory limit) initialized via `scripts/init-postgres.sql` with exact 8-column schema parity.
  - Supports **Indexed** (B-tree on `user_id` & `expires_at`), **Unindexed / PK-only** (HOT updates on `session_refresh`), and **Async WAL** (`synchronous_commit = off`) benchmark modes.
  - See [SQL_TEAMMATE_CONTRACT.md](SQL_TEAMMATE_CONTRACT.md) for the SQL implementation guide.
- **Shared Repository Contract (`src/repositories/base.py`):** Both engines implement `SessionRepositoryProtocol`.
- **Clean Separation of Demo vs. Benchmarks:**
  - `src/api.py` wraps both repositories in one FastAPI app (`/nosql/*` and `/sql/*`) for live side-by-side Swagger UI (`/docs`) demos on a single laptop.
  - `src/benchmark.py` imports and calls the repository classes **directly** (bypassing HTTP/FastAPI completely) so HTTP overhead never contaminates database latency metrics.

---

## Project Layout

```text
docker-compose.yml               # Couchbase KV (+ init sidecar) + PostgreSQL 16
scripts/
  init-couchbase.sh              # Idempotent Couchbase Data-only cluster + bucket setup
  init-postgres.sql              # PostgreSQL `sessions` table + secondary indexes
src/
  config.py                      # Unified Couchbase + PostgreSQL settings (.env)
  models.py                      # Shared Pydantic v2 models
  generator.py                   # Deterministic synthetic session generator (avg 2.0 sessions/user)
  repositories/
    base.py                      # Shared SessionRepositoryProtocol
    couchbase_repo.py            # Pure KV Couchbase implementation
    postgres_repo.py             # PostgreSQL 16 implementation (teammate)
  api.py                         # Unified FastAPI app (`/nosql/*` + `/sql/*`)
  benchmark.py                   # Direct-driver benchmark suite (`--engine nosql|sql|all`)
  plot_results.py                # High-DPI matplotlib charts & SQL vs. NoSQL comparisons
SQL_TEAMMATE_CONTRACT.md         # Implementation guide for the PostgreSQL repository
```

---

## Quick Start

### 1. Configure Environment (Optional)

Defaults work out of the box, or copy `.env.example` to `.env`:

```bash
cp .env.example .env
```

### 2. Start Databases (Docker)

```bash
# Start BOTH Couchbase KV and PostgreSQL 16 together:
docker compose up -d

# Or start only one engine while developing:
docker compose up -d couchbase couchbase-init
docker compose up -d postgres
```

Verify initialization finished cleanly:

```bash
docker compose ps -a
docker compose logs couchbase-init
```

### 3. Inspect Data

- **Couchbase Web Console:** Open **http://localhost:8091** (`Administrator` / `password123`) -> **Buckets -> `sessions` -> Documents** to inspect `session:<uuid>` and `user_sessions:<user_id>` keys.
- **PostgreSQL (`psql`):**
  ```bash
  docker compose exec postgres psql -U postgres -d sessions -c "\d sessions"
  ```

### 4. Install Python Dependencies (`uv`)

```bash
uv sync
```

### 5. Run the Unified FastAPI Demo Server (`/docs`)

```bash
uv run uvicorn src.api:app --reload --port 8000
```

Open Swagger UI at **http://localhost:8000/docs** to demo both engines side-by-side without restarting:
- `GET /health` — Combined status for both Couchbase KV and PostgreSQL
- **`/nosql/*`** (`NoSQL — Couchbase KV`) & **`/sql/*`** (`SQL — PostgreSQL`):
  - `GET /{engine}/health`
  - `POST /{engine}/sessions`
  - `GET /{engine}/sessions/{session_id}`
  - `PATCH /{engine}/sessions/{session_id}/refresh`
  - `DELETE /{engine}/sessions/{session_id}`
  - `GET /{engine}/users/{user_id}/sessions`
  - `DELETE /{engine}/users/{user_id}/sessions`

### 6. Run the Benchmark Suite (1k / 10k / 100k)

```bash
# Couchbase KV (NoSQL) only:
uv run python -m src.benchmark --engine nosql

# PostgreSQL (SQL) — indexed, unindexed, or all modes:
uv run python -m src.benchmark --engine sql --sql-mode indexed
uv run python -m src.benchmark --engine sql --sql-mode all

# Full side-by-side run on the same laptop:
uv run python -m src.benchmark --engine all --sql-mode all
```

Results are saved to `results/nosql_benchmarks.{json,csv}` and `results/sql_benchmarks*.{json,csv}`.

### 7. Generate High-DPI Charts

```bash
uv run python -m src.plot_results
```

Charts are saved to `results/charts/`:
- **NoSQL-only:** `nosql_latency_scaling.png`, `nosql_latency_percentiles.png`, `nosql_bulk_insert_throughput.png`
- **Auto-generated when `results/sql_benchmarks*.json` exists:** `comparison_latency_scaling.png`, `comparison_bulk_throughput.png`, `comparison_max_scale_summary.png`

---

## Stop / Reset Docker Stack

```bash
# Stop containers (preserves volumes)
docker compose down

# Stop and wipe all Couchbase + PostgreSQL data
docker compose down -v
```
