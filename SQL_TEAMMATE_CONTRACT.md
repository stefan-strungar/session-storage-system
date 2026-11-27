# SQL Teammate Benchmark & Schema Contract

This document defines the exact parity schema, benchmark protocol, durability notes, and JSON output contract so the SQL (PostgreSQL) benchmark results plug straight into `src/plot_results.py` to generate side-by-side **SQL vs. Couchbase KV** charts automatically.

---

## 1. Parity Table Schema (PostgreSQL)

Create a `sessions` table matching the exact 8 fields stored in Couchbase JSON documents:

```sql
CREATE TABLE sessions (
    session_id  UUID PRIMARY KEY,           -- UUIDv4 (matches `session:<session_id>`)
    user_id     INTEGER NOT NULL,           -- ~50% unique user_ids (avg 2.0 sessions/user)
    ip_address  VARCHAR(45) NOT NULL,       -- IPv4 / IPv6 string
    device      VARCHAR(100) NOT NULL,      -- e.g. 'Android / Chrome'
    created_at  TIMESTAMPTZ NOT NULL,       -- UTC ISO-8601
    last_active TIMESTAMPTZ NOT NULL,       -- UTC ISO-8601
    expires_at  TIMESTAMPTZ NOT NULL,       -- UTC ISO-8601
    is_active   BOOLEAN NOT NULL DEFAULT TRUE
);
```

### Two Recommended SQL Runs (Indexed vs. Unindexed / HOT Updates)

Indexing `expires_at` disables PostgreSQL **HOT (Heap-Only Tuple)** updates whenever `session_refresh` updates `expires_at`, adding B-tree write overhead. Running **both** configurations highlights this classic relational trade-off:

1. **Unindexed / PK-only (`results/sql_benchmarks_unindexed.json`)**: Only `PRIMARY KEY (session_id)`. Allows HOT updates on `session_refresh`, but `logout_all_devices` (`WHERE user_id = %s`) degrades to an O(N) sequential scan at 100k.
2. **Indexed (`results/sql_benchmarks.json`)**: Adds both secondary indexes:
   ```sql
   CREATE INDEX idx_sessions_user_id ON sessions (user_id);
   CREATE INDEX idx_sessions_expires_at ON sessions (expires_at);
   ```
   Speeds up `logout_all_devices` and expiry sweeps via B-tree lookup, at the cost of extra B-tree maintenance on `bulk_insert` and `session_refresh`.

`src/plot_results.py` automatically detects **every** `results/sql_benchmarks*.json` file and plots all of them side-by-side against Couchbase KV!

---

## 2. Docker Setup (In the SQL Repository)

PostgreSQL lives in the SQL repository's own `docker-compose.yml`. For fair hardware/memory parity with Couchbase's 512 MB RAM quota, you can use:

```yaml
services:
  postgres:
    image: postgres:16-alpine
    container_name: postgres-sessions
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: password123
      POSTGRES_DB: sessions
    ports:
      - "5432:5432"
    mem_limit: 512m
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres -d sessions"]
      interval: 5s
      timeout: 5s
      retries: 10

volumes:
  postgres_data:
```

---

## 3. Exact Benchmark Protocol (Must Match Both Sides)

**Critical Rule:** Call the PostgreSQL driver directly inside your benchmark script — **do NOT go through HTTP/FastAPI**.

Run across the exact same **3 dataset scales**:
- `1,000` sessions (`500` unique `user_id`s, avg `2.0` sessions/user)
- `10,000` sessions (`5,000` unique `user_id`s, avg `2.0` sessions/user)
- `100,000` sessions (`50,000` unique `user_id`s, avg `2.0` sessions/user)

### Exact Step Order & Data-Depletion Prevention

Follow this exact sequence at each scale so neither side runs out of data or hits missing rows:

1. **Reset cleanly:** `TRUNCATE TABLE sessions;` before each scale.
2. **Bulk Insert (`bulk_insert`) — Agreed Method: 500-row batched `INSERT`:**
   - Insert all `N` rows in **batches of 500 rows** (strict batch-size parity with Couchbase `upsert_multi(chunk_size=500)`):
     - **`psycopg` (v3, recommended):** multi-row `INSERT INTO sessions (...) VALUES (%s, ...), (%s, ...)` with 500 rows per statement (or `cur.executemany(...)` in chunks of 500 inside a single transaction/commit per chunk).
     - **`psycopg2` (v2):** `psycopg2.extras.execute_values(cur, "INSERT INTO sessions (...) VALUES %s", rows, page_size=500)`.
   - *(Do NOT use `COPY FROM STDIN` for the primary parity comparison, as it bypasses normal SQL statement processing; if you also measure `COPY`, keep it as a separate note.)*
   - Record `total_seconds` and `throughput_ops_sec = N / total_seconds`.
3. **Warm up:** Run `50` random point reads before starting timers.
4. **Non-destructive timed ops (`1,000` iterations each via `time.perf_counter()`, converted to ms):**
   - **`point_read`** (randomly sampled existing `session_id`s):
     ```sql
     SELECT * FROM sessions
     WHERE session_id = %s AND is_active = TRUE AND expires_at > NOW();
     ```
   - **`session_refresh`** (randomly sampled existing `session_id`s):
     ```sql
     UPDATE sessions
     SET last_active = NOW(), expires_at = NOW() + INTERVAL '1800 seconds'
     WHERE session_id = %s;
     ```
     *(Commit each statement to match single-request web semantics.)*
5. **Destructive timed ops (`1,000` iterations each — preventing data depletion):**
   - **At `10,000` and `100,000` scales** (where `unique_users >= 2,000`):
     - Before running deletes, **reserve `1,000` distinct `user_id`s** for `logout_all_devices`.
     - Run **`single_logout`** (`DELETE FROM sessions WHERE session_id = %s;`) on `1,000` distinct `session_id`s whose `user_id` is **NOT** in the reserved set.
     - Run **`logout_all_devices`** (`DELETE FROM sessions WHERE user_id = %s;`) on the `1,000` reserved `user_id`s (every single call deletes real active rows).
   - **At `1,000` scale** (only `500` unique `user_id`s exist):
     - Run **`single_logout`** on all `1,000` existing `session_id`s.
     - Then for **`logout_all_devices`**, execute **2 untimed re-seed passes**:
       - Pass 1: `TRUNCATE TABLE sessions;`, untimed bulk-insert `1,000` fresh sessions (`500` users), then time `logout_all_devices` on all `500` users.
       - Pass 2: `TRUNCATE TABLE sessions;`, untimed bulk-insert `1,000` fresh sessions (`500` users), then time `logout_all_devices` on all `500` users.
       - Combine all `1,000` timed durations for `mean`, `p50`, `p95`, `p99`.
6. **Compute statistics:** `mean_ms`, `p50_ms`, `p95_ms`, `p99_ms` for every operation at every scale.
7. **Optional Expiration Sweep Note:** Measure `DELETE FROM sessions WHERE expires_at <= NOW();` separately to contrast against Couchbase's zero-query native TTL expiration.

---

## 4. Important Methodological Caveat: Durability Guarantees

Both engines are benchmarked at their **out-of-the-box defaults**:
- **PostgreSQL default (`synchronous_commit = on`):** Waits for WAL `fsync` to disk before acknowledging every committed write (strict ACID durability).
- **Couchbase default (`DurabilityLevel.NONE`):** Acknowledges writes from **RAM** and flushes asynchronously to `couchstore` on disk.

**Call this out explicitly in the presentation/report!** For ephemeral social-media sessions, relaxing synchronous disk durability is an intentional architectural trade-off (if a node fails, users simply re-authenticate) that buys sub-millisecond O(1) latency. Optionally, you may also run a bonus PostgreSQL test with `SET synchronous_commit = off` to isolate durability cost from SQL/index overhead.

---

## 5. Exact JSON Output Contract

Save your primary run at `results/sql_benchmarks.json` (and optional unindexed run at `results/sql_benchmarks_unindexed.json`).

> **Note:** All numeric values below are **illustrative schema placeholders only** — replace every field with actual measured benchmark results.

```json
{
  "system": "PostgreSQL 16 (Indexed)",
  "engine": "sql",
  "bulk_insert_method": "batched_insert_500",
  "durability": "synchronous_commit=on (PostgreSQL default)",
  "timestamp_utc": "2026-11-27T16:45:00Z",
  "iterations_per_op": 1000,
  "scales": [
    {
      "dataset_size": 1000,
      "bulk_insert": {
        "total_seconds": 0.0,
        "throughput_ops_sec": 0.0
      },
      "operations": {
        "point_read": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 },
        "session_refresh": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 },
        "single_logout": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 },
        "logout_all_devices": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 }
      }
    },
    {
      "dataset_size": 10000,
      "bulk_insert": { "total_seconds": 0.0, "throughput_ops_sec": 0.0 },
      "operations": {
        "point_read": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 },
        "session_refresh": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 },
        "single_logout": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 },
        "logout_all_devices": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 }
      }
    },
    {
      "dataset_size": 100000,
      "bulk_insert": { "total_seconds": 0.0, "throughput_ops_sec": 0.0 },
      "operations": {
        "point_read": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 },
        "session_refresh": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 },
        "single_logout": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 },
        "logout_all_devices": { "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0 }
      }
    }
  ]
}
```

### Auto-Generating Side-by-Side Comparison Charts

Drop one or more files matching `results/sql_benchmarks*.json` into `results/` (e.g. `results/sql_benchmarks.json` and optionally `results/sql_benchmarks_unindexed.json`), then run:

```bash
uv run python -m src.plot_results
```

`plot_results.py` will automatically detect every `results/sql_benchmarks*.json` file and generate:
- `results/charts/comparison_latency_scaling.png`
- `results/charts/comparison_bulk_throughput.png`
- `results/charts/comparison_max_scale_summary.png`
