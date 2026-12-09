# Demo Setup — Copy & Paste

Run these commands 5 minutes before presenting.

---

## 1. Go to Project Directory

```bash
cd "/home/stefan/dev/master/y1-s1/database/projects/session storage system no sql"
```

---

## 2. Start & Verify Docker Containers

```bash
docker compose up -d
```

```bash
docker compose ps -a
```

Expected:
- `couchbase-sessions` → `Up (healthy)`
- `couchbase-sessions-init` → `Exited (0)`
- `postgres-sessions` → `Up (healthy)`

---

## 3. Wipe Both Databases Clean (Start Empty)

```bash
uv run python -c "
from src.repositories import CouchbaseSessionRepository, PostgresSessionRepository
with CouchbaseSessionRepository() as cb: cb.flush_all()
with PostgresSessionRepository() as pg: pg.setup_schema(indexed=True); pg.flush_all()
print('READY: Both Couchbase and PostgreSQL are empty!')
"
```

---

## 4. Start Unified FastAPI Server (Keep This Terminal Open)

```bash
uv run uvicorn src.api:app --reload --port 8000
```

---

## 5. Open Your 3 Demo Windows

### Window 1 — Unified Swagger UI (Browser)
```text
http://localhost:8000/docs
```

### Window 2 — Couchbase Web Console (Browser)
```text
http://localhost:8091
```
- **Username:** `Administrator`
- **Password:** `password123`
- Go to: **Buckets → `sessions` → Documents**

### Window 3 — PostgreSQL (DBeaver or `psql`)

**DBeaver Connection:**
- **Host:** `localhost`
- **Port:** `5432`
- **Database:** `sessions`
- **Username:** `postgres`
- **Password:** `password123`

**Or Terminal `psql` (Optional):**
```bash
docker compose exec postgres psql -U postgres -d sessions
```

---

## 6. Post-Demo Teardown (Optional)

```bash
# Stop containers (keep data)
docker compose down
```
