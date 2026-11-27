# Social Media Session Storage System — Couchbase KV (NoSQL)

NoSQL (Key-Value) half of the **"Databases for Big Data"** university lab project, built with **Couchbase Community Edition (Docker, Data-only service)** and **Python**.

## Architecture Highlights

- **Pure Key-Value Engine Only:** Couchbase runs with **only the `data` service** enabled (512 MB RAM quota) and bucket `sessions` (`--enable-flush 1`). No SQL++/N1QL queries and no secondary indexes are used anywhere.
- **Primary Key (`session:<session_id>`):** Stores the session JSON payload with **native Couchbase TTL** (default 1800s), so expired sessions vanish automatically with zero cleanup queries.
- **Single Round-Trip Session Refresh:** `SessionRepository.refresh_session()` uses Couchbase Sub-Document `mutate_in` with `MutateInOptions(expiry=...)` to atomically update `last_active` and `expires_at` **and** reset the key's native TTL in one KV packet without fetching or rewriting the whole document. (A pure `collection.touch()` helper `touch_session()` is also provided.)
- **Secondary KV Lookup (`user_sessions:<user_id>`):** Maintains a JSON array of active `session_id`s per user updated atomically via Sub-Document `mutate_in` (`array_addunique` on login, CAS-protected `SD.remove` on single logout, `remove_multi` on "Logout All Devices").
- **Clean Separation of Demo vs. Benchmarks:**
  - `src/api.py` wraps `SessionRepository` in a thin FastAPI app for live Swagger UI (`/docs`) demos.
  - `src/benchmark.py` imports and calls `SessionRepository` **directly** (bypassing HTTP/FastAPI completely) for uncontaminated KV latency measurements.

---

## Quick Start

### 1. Configure Environment (Optional)

Defaults work out of the box, or copy `.env.example` to `.env`:

```bash
cp .env.example .env
```

### 2. Start Couchbase (Docker)

```bash
docker compose up -d
```

The `couchbase-init` sidecar waits for Couchbase to boot, idempotently initializes a single-node Data-only cluster (`512 MB` RAM), and creates the `sessions` bucket with flush enabled.

Verify initialization finished cleanly:

```bash
docker compose ps -a
docker compose logs couchbase-init
```

### 3. Inspect Data in Couchbase Web Console

Open **http://localhost:8091** in your browser:
- **Username:** `Administrator`
- **Password:** `password123`
- Go to **Buckets -> `sessions` -> Documents** to visually inspect `session:<uuid>` and `user_sessions:<user_id>` keys.

### 4. Install Python Dependencies (`uv`)

```bash
uv sync
```

### 5. Run the FastAPI Demo Server (`/docs`)

```bash
uv run uvicorn src.api:app --reload --port 8000
```

Open Swagger UI at **http://localhost:8000/docs** to demo:
- `GET /health`
- `POST /sessions`
- `GET /sessions/{session_id}`
- `PATCH /sessions/{session_id}/refresh`
- `DELETE /sessions/{session_id}`
- `GET /users/{user_id}/sessions`
- `DELETE /users/{user_id}/sessions`

### 6. Run the Full Benchmark Suite (1k / 10k / 100k)

```bash
uv run python -m src.benchmark
```

This flushes the bucket cleanly before each scale (`1,000`, `10,000`, `100,000`), benchmarks bulk insert throughput and 1,000 timed iterations of each KV operation (`point_read`, `session_refresh`, `single_logout`, `logout_all_devices`), runs the standalone native TTL expiration verification (2s TTL + 3s sleep), and saves results to:
- `results/nosql_benchmarks.json`
- `results/nosql_benchmarks.csv`

### 7. Generate High-DPI Charts

```bash
uv run python -m src.plot_results
```

Charts are saved to `results/charts/`:
- `nosql_latency_scaling.png`
- `nosql_latency_percentiles.png`
- `nosql_bulk_insert_throughput.png`

If your SQL teammate drops their metrics at `results/sql_benchmarks.json` (following [SQL_TEAMMATE_CONTRACT.md](SQL_TEAMMATE_CONTRACT.md)), re-running `uv run python -m src.plot_results` automatically generates side-by-side SQL vs. Couchbase KV comparison charts:
- `comparison_latency_scaling.png`
- `comparison_bulk_throughput.png`
- `comparison_max_scale_summary.png`

---

## Stop / Reset Docker Stack

```bash
# Stop containers (preserves volume)
docker compose down

# Stop and wipe all Couchbase data
docker compose down -v
```
