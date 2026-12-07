# Project Walkthrough: Couchbase KV (NoSQL) & Setup Guide (Zero Prior Couchbase Knowledge Needed)

This guide explains **everything** that happens on the shared setup and the **NoSQL (Couchbase)** side of our **Social Media Session Storage System** project—starting from absolute scratch, assuming you have **never heard of or used Couchbase before**. *(PostgreSQL internals are left to your teammate.)*

---

## 1. What Is Couchbase? (Plain-English Crash Course)

If you have only used SQL databases like PostgreSQL or MySQL, think of **Couchbase** as a **memory-first NoSQL database** that sits halfway between:
- **Redis / Memcached** (ultra-fast in-memory Key-Value stores), and
- **MongoDB** (persistent JSON document databases).

### How It Differs from a Traditional SQL Database
- **Memory-first (not disk-first):** Every bucket in Couchbase has a built-in managed RAM cache right in front of disk storage (`couchstore`). When your code reads or writes a session, Couchbase serves it **directly from RAM** and quietly saves a copy to disk in the background.
- **No tables, rows, or joins:** Instead of tables with columns, you store **Key -> JSON Value** pairs—just like a massive, networked Python `dict` that persists to disk.
- **Modular services (and why we turned almost everything OFF):** Couchbase is a platform with several optional engines (`data`, `query`, `index`, `search`, `analytics`). In this project we enabled **ONLY the `data` service** (the pure Key-Value engine). We deliberately turned OFF Couchbase's SQL-like query engine (`N1QL`/`SQL++`) and secondary indexes so our project strictly demonstrates the **Key-Value NoSQL paradigm** and keeps RAM low (`512 MB`).

### Couchbase Glossary (Translating Every Term Used in Our Code)

| Couchbase Term | Plain-English Meaning | Closest SQL Equivalent |
| --- | --- | --- |
| **Cluster** | One or more Couchbase servers running together. Ours is a 1-node cluster in Docker. | Database server / instance |
| **Bucket** (`sessions`) | Top-level container with its own RAM quota (`512 MB`) and disk engine (`couchstore`). | A database (`CREATE DATABASE sessions`) |
| **Collection** (`default_collection()`) | Subgroup inside a bucket that holds documents. We just use the default one. | A table |
| **Document (Key + Value)** | A unique string key (e.g. `session:abc-123`) paired with a JSON object. | A row (Primary Key + columns) |
| **vBucket** | Couchbase splits a bucket into **1,024 hash partitions** called vBuckets. Our Python SDK hashes the key locally, immediately knows which vBucket owns it, and fetches it in **$O(1)$ time** over binary port `11210`—no SQL parser, no query planner, no B-tree traversal. | Hash-partitioned primary-key lookup |
| **Native TTL (Expiry)** | A countdown timer (in seconds) stored in a key's metadata. When it hits `0`, the key vanishes automatically—**zero cleanup queries needed**. | No built-in equivalent (SQL needs `WHERE expires_at > NOW()` + periodic `DELETE` sweeps) |
| **Sub-Document API (`mutate_in` / `lookup_in`)** | Normally in a KV store, changing 1 field in a JSON object forces you to download the whole JSON, edit it in Python, and re-upload the whole JSON. Couchbase's Sub-Document API lets you read or edit **only specific fields** (like `last_active` or `user_id`) on the server in a **single network round-trip**. | `SELECT col` or `UPDATE table SET col = ...` |
| **CAS (Compare-And-Swap)** | A hidden 64-bit version stamp on every document that changes on every write. Sending `cas=old_version` tells Couchbase: *"Apply this edit ONLY if nobody else modified the document since I read it."* If someone did, Couchbase throws `CASMismatchException` and our code retries. | Optimistic locking (`WHERE version = ...`) |
| **Bucket Flush (`flush_bucket`)** | Wipes every document in the bucket asynchronously in the background. Used to reset cleanly between benchmarks. | `TRUNCATE TABLE sessions` |
| **Port `8091` vs. `11210`** | `8091` is the HTTP Web Console (open `http://localhost:8091` in your browser to inspect documents visually) and admin REST API. `11210` is the fast **binary KV protocol** our Python SDK uses for all reads/writes. | pgAdmin (HTTP) vs. port `5432` (wire protocol) |

---

## 2. Big-Picture Project Architecture

Our repository is a **single joint monorepo** so both Couchbase KV and PostgreSQL share everything except the database-specific repository class:

```text
docker-compose.yml              -> Starts Couchbase KV + init sidecar + PostgreSQL 16
scripts/
  init-couchbase.sh             -> Auto-configures Couchbase (Data-only, 512 MB, `sessions` bucket)
  init-postgres.sql             -> Auto-creates PostgreSQL table & indexes
src/
  config.py                     -> Reads connection settings from `.env` (or uses working defaults)
  models.py                     -> Shared Pydantic v2 models (exact 8-field session payload)
  generator.py                  -> Fast synthetic dataset generator (avg 2.0 sessions per user)
  repositories/
    base.py                     -> Shared `SessionRepositoryProtocol` interface (contract)
    couchbase_repo.py           -> YOUR Couchbase pure Key-Value implementation
    postgres_repo.py            -> Teammate's PostgreSQL implementation
  api.py                        -> Unified FastAPI demo app (`/nosql/*` & `/sql/*` in one Swagger UI)
  benchmark.py                  -> Direct-driver benchmark runner (NO HTTP!) for 1k / 10k / 100k
  plot_results.py               -> Generates 300-DPI charts + side-by-side SQL vs. NoSQL comparisons
```

**Key design rule:** FastAPI (`src/api.py`) is **only** for live browser demos (`/docs`). Benchmarks (`src/benchmark.py`) import `CouchbaseSessionRepository` and `PostgresSessionRepository` **directly** so HTTP/JSON overhead never contaminates database latency measurements.

---

## 3. How Docker & Startup Work

### `docker-compose.yml`
Running `docker compose up -d` launches 3 containers:
1. **`couchbase` (`couchbase:community`):** The Couchbase server container. Its healthcheck pings `http://localhost:8091/pools` every 5 seconds until the server responds.
2. **`couchbase-init` (one-shot setup container):** Waits until `couchbase` is healthy, runs `scripts/init-couchbase.sh`, and then exits cleanly (`restart: "no"`). Because it's **idempotent**, restarting Docker later won't crash or wipe your data—it detects the cluster/bucket already exist and skips setup.
3. **`postgres` (`postgres:16-alpine`):** Your teammate's database, capped at `mem_limit: 512m` to match Couchbase's 512 MB RAM quota.

### What `scripts/init-couchbase.sh` Actually Does
1. Waits for Couchbase's REST API (`http://couchbase:8091/pools`) to come online.
2. Initializes a single-node cluster named `sessions-kv-cluster` with **`--services data`** (KV-only) and **`--cluster-ramsize 512`** (`512 MB`).
3. Creates the `sessions` bucket with:
   - `--bucket-type couchbase` (RAM-first + disk persistence)
   - `--storage-backend couchstore` (Couchbase's standard on-disk storage engine)
   - `--bucket-ramsize 512` (`512 MB` RAM quota)
   - `--bucket-replica 0` (single node, so no replication overhead)
   - `--enable-flush 1` (allows our benchmark script to wipe the bucket cleanly between 1k / 10k / 100k runs)
4. Polls until Couchbase reports `"status":"healthy"`.

### Configuration (`src/config.py` & `.env.example`)
`Settings` loads defaults automatically (`Administrator` / `password123`, host `localhost`, bucket `sessions`, `default_session_ttl = 1800` seconds = 30 minutes, `bulk_chunk_size = 500`), so everything runs out of the box even without creating a `.env` file.

---

## 4. How We Model Sessions Without SQL (The Two-Key Pattern)

### The 8-Field Session Document (`src/models.py`)
Every session stored in Couchbase has the exact same 8 fields as a row in PostgreSQL:

```json
{
  "session_id": "550e8400-e29b-41d4-a716-446655440000",
  "user_id": 42,
  "ip_address": "192.168.1.10",
  "device": "Android / Chrome",
  "created_at": "2026-12-07T09:00:00Z",
  "last_active": "2026-12-07T09:00:00Z",
  "expires_at": "2026-12-07T09:30:00Z",
  "is_active": true
}
```

### The Core Key-Value Problem — And Our Solution
In a pure Key-Value store, you **cannot** run `SELECT * FROM sessions WHERE user_id = 42` because there are no SQL queries or secondary indexes. You can **only** look up documents if you already know their exact key!

So we store **two kinds of keys** in the `sessions` bucket:

1. **Primary Session Key: `session:<session_id>`**
   - **Value:** The 8-field JSON document above.
   - **TTL:** Native Couchbase expiry (`1800s` default).
   - **Used for:** Every authenticated HTTP request (`get_session`), sliding-window keepalive (`refresh_session`), and single-device logout (`delete_session`).

2. **Secondary Lookup Key (Manual Inverted Index): `user_sessions:<user_id>`**
   - **Value:** A tiny JSON array of that user's active session IDs:
     ```json
     ["550e8400-...", "7f9c2a10-..."]
     ```
   - **Used for:** "Show my active devices" (`get_user_sessions`) and **"Logout All Devices"** (`logout_all_devices`) in $O(1)$ lookups—zero table scans!

> You can actually see both key types live in your browser at **http://localhost:8091** (`Administrator` / `password123`) -> **Buckets -> `sessions` -> Documents**.

---

## 5. Step-by-Step Walkthrough of `src/repositories/couchbase_repo.py`

Here is exactly what each method does when called by FastAPI or the benchmark suite:

### 1. Connecting & Health (`connect`, `is_healthy`)
- Connects to `couchbase://localhost` using `PasswordAuthenticator`, waits until the KV service is ready (`wait_until_ready`), and opens `bucket.default_collection()`.
- In FastAPI startup/healthchecks, we pass a short `2.0s` timeout (`connect_timeout` + `bootstrap_timeout`) so if Couchbase isn't running, the server still boots in ~2 seconds instead of hanging.
- `is_healthy()` sends a lightweight KV `ping()`.

### 2. Login / Create Session (`create_session`)
1. Calls `collection.upsert("session:<id>", payload, UpsertOptions(expiry=timedelta(seconds=ttl)))` — writes the JSON document with native Couchbase TTL.
2. Calls Sub-Document `mutate_in` on `user_sessions:<user_id>` with `SD.array_addunique("", session_id)` and `StoreSemantics.UPSERT` — atomically creates the array if it's the user's first device, or appends the new `session_id` without downloading the array (and ignores duplicates via `PathExistsException`).

### 3. Bulk Seed (`bulk_create_sessions`)
Used by benchmarks to load 1,000 / 10,000 / 100,000 sessions quickly:
1. Splits the `N` sessions into **chunks of 500** and calls `collection.upsert_multi(docs, UpsertMultiOptions(expiry=ttl))` (matching PostgreSQL's 500-row batched `INSERT`). Includes an automatic retry loop with brief backoff if Couchbase signals temporary backpressure (`TemporaryFailException`).
2. Groups all session IDs by `user_id` and writes all `~N/2` `user_sessions:<user_id>` documents in chunks of 500 via `upsert_multi`.
3. **Important for fairness:** Both steps are inside the timed `bulk_insert` window—because PostgreSQL is also updating its B-tree secondary indexes during `INSERT`.

### 4. Auth Check / Point Read (`get_session` -> benchmarked as `point_read`)
- Single $O(1)$ call: `collection.get("session:<id>")`.
- If the session doesn't exist **or** its native TTL expired, Couchbase throws `DocumentNotFoundException` and we return `None`.

### 5. Sliding-Window Refresh (`refresh_session` -> benchmarked as `session_refresh`)
Every time a user scrolls or clicks in a social media app, we want to update `last_active`, extend `expires_at`, and reset the 30-minute expiration timer.
- Instead of reading the whole JSON document and rewriting it, we use **one single Sub-Document KV call**:
  ```python
  self.collection.mutate_in(
      session_key(session_id),
      [
          SD.upsert("last_active", last_active_str),
          SD.upsert("expires_at", expires_at_str),
      ],
      MutateInOptions(expiry=timedelta(seconds=ttl)),
  )
  ```
- In **1 network packet**, Couchbase patches only those 2 fields in place AND resets the key's native TTL! *(We also implemented `touch_session()` using pure `collection.touch()`, which resets only the TTL metadata without touching the JSON at all.)*

### 6. Single-Device Logout (`delete_session` -> benchmarked as `single_logout`)
To log out 1 device cleanly, we must delete `session:<id>` AND remove that ID from `user_sessions:<user_id>`:
1. Sub-Doc `lookup_in("session:<id>", [SD.get("user_id")])` — fetches **only** the integer `user_id`, not the whole JSON document.
2. `collection.remove("session:<id>")` — deletes the session.
3. `_remove_session_from_user_index(user_id, session_id)` — runs an **optimistic CAS loop** (up to 5 retries): reads `user_sessions:<uid>` + its `cas`; if this was the user's last device, deletes the whole `user_sessions:<uid>` key with `RemoveOptions(cas=res.cas)`; otherwise removes just that array element via `mutate_in([SD.remove(f"[{idx}]")], MutateInOptions(cas=res.cas))`.
- *Notice:* Because `single_logout` takes **3 sequential KV round-trips** (lookup `user_id` -> remove session -> CAS read+update on `user_sessions`), its latency (`~0.60 ms`) is higher than a 1-round-trip `point_read` (`~0.14 ms`) and even slightly higher than `logout_all_devices` (`~0.45 ms`)!

### 7. List Active Devices (`get_user_sessions`)
1. `get("user_sessions:<uid>")` to fetch the list of `session_id`s.
2. Batched `get_multi(["session:<id1>", "session:<id2>", ...])` to fetch all of the user's sessions in parallel.
3. **Lazy TTL cleanup:** If any `session:<id>` already expired via native TTL (so it's missing from `get_multi`), it cleans those stale IDs out of `user_sessions:<uid>` using optimistic CAS (`replace` or `remove`).

### 8. Logout All Devices (`logout_all_devices`)
1. `get("user_sessions:<uid>")` to get all session IDs for that user.
2. `remove_multi(["session:<id1>", "session:<id2>", ...])` — deletes all devices in **one batched KV call**.
3. `remove("user_sessions:<uid>")` — deletes the user's index document.
- Total cost depends only on how many devices that user has (~2 on average), **not** on whether the database has 1,000 or 100,000 total sessions!

### 9. Clean Benchmark Reset (`flush_all`)
Because Couchbase's `flush_bucket()` runs **asynchronously** in the background:
1. Writes a tiny marker document (`__benchmark_flush_sentinel__`).
2. Calls `cluster.buckets().flush_bucket("sessions")`.
3. Polls every 200ms until **both** the sentinel returns `DocumentNotFoundException` **and** Couchbase's REST stats endpoint reports `basicStats.itemCount == 0`.

---

## 6. Shared FastAPI Demo (`src/api.py`)

- Provides an interactive browser UI at **http://localhost:8000/docs** (`uv run uvicorn src.api:app --reload --port 8000`).
- Uses a router factory (`create_session_router`) so **both engines expose the exact same 7 routes** side-by-side without restarting the server:
  - `GET /health` — Combined health for both Couchbase KV & PostgreSQL
  - `/nosql/*` (`NoSQL — Couchbase KV`) & `/sql/*` (`SQL — PostgreSQL`):
    - `GET /{engine}/health`
    - `POST /{engine}/sessions` (create / login)
    - `GET /{engine}/sessions/{session_id}` (validate)
    - `PATCH /{engine}/sessions/{session_id}/refresh` (extend TTL)
    - `DELETE /{engine}/sessions/{session_id}` (single logout)
    - `GET /{engine}/users/{user_id}/sessions` (list devices)
    - `DELETE /{engine}/users/{user_id}/sessions` (logout all devices)
- Resilient startup: if one database container is stopped, the other engine still works 100% normally.

---

## 7. Generator, Benchmarks & Charts

### Synthetic Data Generator (`src/generator.py`)
- Uses `seed = 42`, 16 realistic device labels (`Android / Chrome`, `iOS / Safari`, etc.), and 1,024 precomputed IPv4 strings (much faster than `faker`).
- Uses `SessionRecord.model_construct(...)` to skip redundant per-object validation when creating 100,000 sessions.
- Sets `num_users = count // 2`, guarantees every user in `1..num_users` gets **at least 1 session**, randomly assigns the rest, and shuffles—producing an exact average of **2.0 active sessions per user** (1 to 5+ devices).

### Benchmark Harness (`src/benchmark.py`)
Runs directly against the repository classes (**zero FastAPI/HTTP overhead**) at **1,000**, **10,000**, and **100,000** sessions (`1,000` timed iterations each using Python's high-resolution `time.perf_counter()`):
1. `flush_all()` (empty database)
2. Timed `bulk_create_sessions()` (500-item batches) -> `total_seconds` & `throughput_ops_sec`
3. `50` untimed warmup point reads (warms connections & caches)
4. `1,000` timed `point_read`s and `1,000` timed `session_refresh`es (random existing keys)
5. **Destructive tests without running out of data:**
   - **At 10k & 100k:** Reserves `1,000` distinct users up front for `logout_all_devices`. Runs `single_logout` only on sessions belonging to *other* users, then runs `logout_all_devices` on the `1,000` reserved users. Every single delete hits real rows!
   - **At 1k** (only `500` unique users exist): Runs `single_logout` on all `1,000` sessions, then performs **2 untimed re-seed passes** (flush -> insert 1k sessions -> time `logout_all_devices` on all 500 users) and combines all `1,000` timings.
6. Computes `mean_ms`, `p50_ms` (median), `p95_ms`, and `p99_ms` with `numpy`.
7. **Standalone Native TTL Verification:** Inserts 1 session with a `2s` TTL, verifies immediate read succeeds, sleeps `3s`, verifies read returns `None` (`cleanup_query_required: false`), and verifies lazy secondary-index cleanup.

### Your Measured Couchbase KV Results (`results/nosql_benchmarks.json`)

| Scale | Bulk Insert | Point Read mean (p95) | Session Refresh mean (p95) | Single Logout mean (p95) | Logout All Devices mean (p95) |
| --- | --- | --- | --- | --- | --- |
| **1,000** | 23,259/s (0.04s) | 0.14 ms (0.21 ms) | 0.20 ms (0.25 ms) | 0.60 ms (0.82 ms) | 0.45 ms (0.60 ms) |
| **10,000** | 24,214/s (0.41s) | 0.14 ms (0.19 ms) | 0.21 ms (0.31 ms) | 0.59 ms (0.70 ms) | 0.45 ms (0.56 ms) |
| **100,000** | 22,579/s (4.43s) | 0.15 ms (0.22 ms) | 0.22 ms (0.29 ms) | 0.64 ms (0.82 ms) | 0.46 ms (0.57 ms) |

- **Native TTL Verification:** Passed (`2s` TTL + `3s` sleep -> expired automatically with zero cleanup queries).
- **Headline takeaway:** Across a **100x increase** in dataset size (`1k -> 100k`), every Couchbase KV operation stays completely **flat $O(1)$** (sub-millisecond).

---

## 8. Likely Presentation / Professor Questions & Ready Answers

**Q1: "Why did you disable N1QL/Query and Index services in Couchbase?"**
> To strictly test the **Key-Value NoSQL paradigm** against Relational SQL, and keep RAM footprint low (`512 MB`, matching PostgreSQL's `512 MB` container limit). Every operation uses binary KV protocol (`11210`) + Sub-Document API only.

**Q2: "How does 'Logout All Devices' work if you can't run `WHERE user_id = ?`?"**
> We maintain a manual inverted-index key `user_sessions:<user_id>` storing a JSON array of active `session_id`s. Logging out all devices is just 1 `get` on `user_sessions:<uid>`, 1 batched `remove_multi` on those session keys, and 1 `remove` on the index key—so it stays flat at `~0.45 ms` at 100k sessions (whereas unindexed PostgreSQL jumps to `5.33 ms` due to an $O(N)$ sequential scan).

**Q3: "Why is `single_logout` (`0.64 ms`) slower than `point_read` (`0.15 ms`) and even `logout_all_devices` (`0.46 ms`)?"**
> `point_read` is 1 KV round-trip. `logout_all_devices` already knows `user_id`, so it does `get` + `remove_multi` + `remove` without needing CAS. `single_logout` only receives `session_id`, so it does: (1) Sub-Doc `lookup_in` to read `user_id`, (2) `remove` the session, and (3) a CAS-protected `get` + `mutate_in`/`remove` on `user_sessions:<uid>` to keep the user's device list consistent under concurrency.

**Q4: "Is Couchbase's speed partly because it doesn't `fsync` to disk on every write?"**
> **Yes — and that's a deliberate architectural trade-off we explicitly measured!** Couchbase's default (`DurabilityLevel.NONE`) acknowledges writes from RAM and flushes asynchronously to `couchstore` on disk, while PostgreSQL's default (`synchronous_commit = on`) waits for WAL `fsync` on every commit. That's why we also benchmarked PostgreSQL with `synchronous_commit = off` (Async WAL): it isolates the durability cost from SQL/index overhead. For **ephemeral sessions** (not bank transfers!), RAM-first speed is ideal because worst-case node failure simply asks users to log in again.

**Q5: "Why did PostgreSQL beat Couchbase on bulk insert throughput (`~31–49k/s` vs `~23k/s`)?"**
> In PostgreSQL, a single multi-row SQL `INSERT` sends 500 rows in one statement/commit. In Couchbase KV, `bulk_create_sessions` writes **150,000 individual KV documents** at 100k scale (`100,000` `session:<id>` docs with TTL + `50,000` `user_sessions:<uid>` docs), each serialized as its own JSON document and acknowledged individually over the KV protocol. Bulk seeding is a benchmark setup step; in real social-media traffic, steady-state `point_read` and `session_refresh` dominate >95% of load—where Couchbase KV shines (`0.15 ms` read, `0.22 ms` refresh).

**Q6: "How do expired sessions get cleaned up in Couchbase vs. SQL?"**
> Couchbase has **native per-key TTL**: when a session's 1,800s timer hits zero, Couchbase automatically rejects reads and reclaims it with zero cleanup queries. Stale IDs in `user_sessions:<uid>` are lazily pruned on `get_user_sessions`. In SQL, expired rows stay in the table until an explicit background `DELETE FROM sessions WHERE expires_at <= NOW()` sweep removes them (which adds write/vacuum load).
