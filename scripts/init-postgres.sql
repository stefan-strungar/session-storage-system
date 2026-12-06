-- PostgreSQL 16 parity schema matching the 8-field Couchbase session document.
-- Mounted into /docker-entrypoint-initdb.d/ for automatic first-boot initialization.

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
