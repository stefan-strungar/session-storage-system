# Live Demo — Copy & Paste Commands & Payloads

Keep this file open next to Swagger UI (`http://localhost:8000/docs`), Couchbase Console (`http://localhost:8091`), and DBeaver.

---

## Step 1 — Verify Both Engines (`GET /health`)

In Swagger UI → **`System → GET /health`** → **Try it out → Execute**

*(Confirms both `couchbase-kv` and `postgresql-16` return `"status": "ok"`.)*

---

## Step 2 — Multi-Device Login (`user_id = 42`)

Run BOTH payloads on **`POST /nosql/sessions`** AND **`POST /sql/sessions`**:

### Device 1 Payload
```json
{
  "user_id": 42,
  "ip_address": "192.168.1.10",
  "device": "Android / Chrome",
  "ttl_seconds": 1800
}
```

### Device 2 Payload
```json
{
  "user_id": 42,
  "ip_address": "192.168.1.25",
  "device": "macOS / Safari",
  "ttl_seconds": 1800
}
```

> Copy one returned `session_id` from **NoSQL** and one from **SQL** for Step 4.

---

## Step 3 — Inspect Raw Storage

### Couchbase Console (`http://localhost:8091`)
- Click **Retrieve Docs** in **Buckets → `sessions` → Documents**
- Show: 2× `session:<uuid>` docs + 1× `user_sessions:42` array

### DBeaver / PostgreSQL SQL Query
```sql
SELECT session_id, user_id, device, last_active, expires_at, is_active
FROM sessions
WHERE user_id = 42;
```

---

## Step 4 — Session Refresh & Logout All Devices

### 4A. Sliding-Window Refresh
Run on **`PATCH /nosql/sessions/{session_id}/refresh`** AND **`PATCH /sql/sessions/{session_id}/refresh`**:
```json
{
  "ttl_seconds": 3600
}
```

### 4B. List Active Devices
- **`GET /nosql/users/42/sessions`** → `active_count: 2`
- **`GET /sql/users/42/sessions`** → `active_count: 2`

### 4C. Logout All Devices
- **`DELETE /nosql/users/42/sessions`** → `revoked_count: 2`
- **`DELETE /sql/users/42/sessions`** → `revoked_count: 2`

### 4D. Confirm Both Empty
- Couchbase Console → click **Retrieve Docs** → `0` docs
- DBeaver:
```sql
SELECT * FROM sessions;
```

---

## Step 5 — Live 10-Second TTL Expiration Finale

### 5A. Create 10s Session on BOTH Engines
Run on **`POST /nosql/sessions`** AND **`POST /sql/sessions`**:
```json
{
  "user_id": 99,
  "ip_address": "10.0.0.5",
  "device": "iOS / Safari (10s TTL Demo)",
  "ttl_seconds": 10
}
```
> Copy both returned `session_id`s!

### 5B. Verify Alive Immediately
- **`GET /nosql/sessions/{cb_session_id}`** → `200 OK`
- **`GET /sql/sessions/{pg_session_id}`** → `200 OK`

### 5C. Wait ~12 Seconds, Then Compare!

1. **API Check (both reject expired session):**
   - **`GET /nosql/sessions/{cb_session_id}`** → `404 Not Found`
   - **`GET /sql/sessions/{pg_session_id}`** → `404 Not Found`

2. **Couchbase Console (`:8091`) → Retrieve Docs:**
   - `session:<cb_session_id>` is **GONE natively** (0 cleanup queries!)
   - `user_sessions:99` still holds the stale ID (no FK cascade in pure KV)

3. **Trigger Lazy Cleanup on Couchbase:**
   - Run **`GET /nosql/users/99/sessions`** → returns `active_count: 0`
   - Click **Retrieve Docs** in Couchbase Console → **`user_sessions:99` is now gone too!**

4. **DBeaver / PostgreSQL Check (expired row STILL on disk!):**
```sql
SELECT session_id, user_id, device, expires_at, NOW() AS current_time
FROM sessions;
```

5. **Run Manual SQL Purge Sweep in DBeaver:**
```sql
DELETE FROM sessions WHERE expires_at <= NOW();
```

6. **Verify SQL Table Now Empty:**
```sql
SELECT * FROM sessions;
```

---

## Optional Bonus — Quick 5-Second Live Benchmark (Only If Asked)

```bash
uv run python -m src.benchmark --engine all --sql-mode indexed --scales 1000 --iterations 200
```

Restore saved 100k benchmark JSONs afterwards:
```bash
git checkout -- results/
```
