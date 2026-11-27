Build the NoSQL (Key-Value) half of a university "Databases for Big Data" lab project: **Social Media Session Storage System** using **Couchbase Community Edition (Docker)** and **Python**.

### 1. Architecture & Strict Constraints
- **Database:** `couchbase:community` running in Docker (`docker-compose.yml`), initialized automatically via a lightweight init sidecar (`couchbase-init`) using `couchbase-cli` (idempotent—safe to re-run without failing if already initialized).
  - Enable **only the Data (`data`) service** (Key-Value engine) to keep Docker RAM low (~512 MB cluster/bucket quota) and strictly adhere to the Key-Value Storage paradigm.
  - Create bucket `sessions` (`--bucket-type couchbase`, `--bucket-ramsize 512`, `--enable-flush 1` so benchmarks can cleanly reset between runs).
  - Expose Web Console on `http://localhost:8091` (for visual inspection) and KV binary port `11210` (plus `8091-8096` and `11207` as needed by the SDK).
- **Pure Key-Value Operations Only:** Do **NOT** use SQL++/N1QL queries or secondary indexes. Use only Couchbase KV operations via the official `couchbase` 4.x Python SDK (`upsert`, `get`, `touch`, `remove`, and Sub-Document `mutate_in` / `lookup_in`).
- **Python Environment:** Use `uv` with `pyproject.toml` (target Python `>=3.11` so `couchbase` 4.7+ `abi3` prebuilt wheels install cleanly without C++ compilation).
- **Thin FastAPI Demo Layer:** Wrap the repository in a clean FastAPI app (`src/api.py`) so Swagger UI (`/docs`) can be used for a live presentation demo.
- **Strict Benchmarking Rule:** The benchmark script (`src/benchmark.py`) MUST import and call `SessionRepository` **directly** (bypassing HTTP/FastAPI completely) so HTTP serialization overhead never contaminates database latency measurements.

### 2. Data Model (Parity Schema for SQL Teammate)
- **Primary Session Key:** `session:<session_id>` (UUIDv4 string)
- **Value (JSON):**

    {
      "session_id": "uuid-v4",
      "user_id": 42,
      "ip_address": "192.168.1.10",
      "device": "Android / Chrome",
      "created_at": "2026-11-27T14:00:00Z",
      "last_active": "2026-11-27T14:05:00Z",
      "expires_at": "2026-11-27T14:35:00Z",
      "is_active": true
    }

- **TTL Handling:** Store every session with a native Couchbase TTL (default 1800s). Refreshing a session must use `collection.touch(key, timedelta(seconds=ttl))` or a Sub-Document `mutate_in` call that updates `last_active` + `expires_at` and resets the key's `expiry` in one KV round-trip without rewriting the whole value—implement and clearly document this.
- **Secondary KV Lookup ("Logout All Devices"):** Maintain a separate KV key `user_sessions:<user_id>` holding a JSON array of active `session_id`s, updated atomically via Couchbase Sub-Document API (`mutate_in` with `array_addunique` on login and cleanup on logout).

### 3. Project Structure to Create
- `docker-compose.yml` + `scripts/init-couchbase.sh`
- `pyproject.toml` (dependencies: `couchbase`, `fastapi`, `uvicorn[standard]`, `pydantic`, `pydantic-settings`, `matplotlib`, `numpy`)
- `.env.example` (host, username, password, bucket name, default TTL)
- `src/config.py` — centralized settings loaded from `.env`
- `src/models.py` — Pydantic v2 request/response and session payload models
- `src/repository.py` — `SessionRepository` implementing:
  - `create_session(session, ttl_seconds)`
  - `bulk_create_sessions(sessions, ttl_seconds)` (chunked `upsert_multi` for fast synthetic population)
  - `get_session(session_id)` (point read / auth validation)
  - `refresh_session(session_id, ttl_seconds)` (native KV `touch` + sub-doc `last_active` / `expires_at` update)
  - `delete_session(session_id)` (logout)
  - `get_user_sessions(user_id)` & `logout_all_devices(user_id)` (secondary KV key pattern)
  - `flush_all()` (uses Couchbase BucketManager flush + waits until bucket is empty)
- `src/api.py` — Thin FastAPI app with lifespan connection management and endpoints:
  - `GET /health`
  - `POST /sessions`
  - `GET /sessions/{session_id}`
  - `PATCH /sessions/{session_id}/refresh`
  - `DELETE /sessions/{session_id}`
  - `GET /users/{user_id}/sessions`
  - `DELETE /users/{user_id}/sessions`
- `src/generator.py` — Fast synthetic data generator (avoid slow `faker` loops; use `uuid.uuid4()`, precomputed IP/device pools, and ~50% unique `user_id` ratio so users average 2 active sessions).
- `src/benchmark.py` — Runs the full experiment across dataset sizes **1,000**, **10,000**, and **100,000**:
  1. Flush bucket cleanly before each scale.
  2. Measure **Bulk Insert** total time (s) and throughput (ops/sec).
  3. Warm up briefly, then run 1,000 timed iterations (using `time.perf_counter()`) for each single-key operation on randomly sampled existing keys:
     - **Point Read / Validate (`get`)**
     - **Session Refresh (`touch` / TTL reset)**
     - **Single Logout (`remove`)**
     - **Logout All Devices (`user_sessions:<id>` lookup + removals)**
  4. Record mean, p50, p95, and p99 latency in milliseconds for each operation at each scale.
  5. Run a standalone **Native TTL Expiration Verification** (insert key with 2s TTL, verify immediate read succeeds, sleep 3s, verify read returns not found with zero cleanup query).
  6. Save structured metrics to `results/nosql_benchmarks.json` and `results/nosql_benchmarks.csv`.
- `src/plot_results.py` — Generates clean, high-DPI `matplotlib` charts saved to `results/charts/` (latency scaling across 1k/10k/100k and bulk insert throughput). If `results/sql_benchmarks.json` is also present, automatically generate side-by-side **SQL vs. Couchbase KV** comparison bar/line charts.
- `SQL_TEAMMATE_CONTRACT.md` — Concise handoff doc for my teammate specifying the exact table schema, operations to benchmark, and the exact JSON schema for `results/sql_benchmarks.json` so their numbers plug straight into `plot_results.py`.
- `README.md` — Exact commands to start Docker, view data in Couchbase Web Console (`http://localhost:8091`), run FastAPI (`/docs`), run benchmarks, and regenerate charts.

### 4. Verification Steps (Execute Before Finishing)
1. Start the Docker stack with `docker compose up -d` and verify `couchbase-init` exits cleanly with code 0 and `http://localhost:8091` is reachable.
2. Install dependencies with `uv sync`.
3. Run an end-to-end smoke test against the FastAPI endpoints (create -> read -> refresh -> logout all -> verify 404).
4. Run `uv run python -m src.benchmark` for 1,000, 10,000, and 100,000 records, then `uv run python -m src.plot_results`, and report the actual benchmark numbers and verify the PNG charts were created.