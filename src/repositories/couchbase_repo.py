"""Pure Key-Value Couchbase repository for Social Media Session Storage.

STRICT CONSTRAINT:
  - Uses ONLY Couchbase Key-Value operations (`upsert`, `upsert_multi`, `get`,
    `get_multi`, `touch`, `remove`, `remove_multi`, and Sub-Document `mutate_in`
    / `lookup_in`).
  - Zero SQL++/N1QL queries and zero secondary indexes.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Iterable

import couchbase.subdocument as SD
from couchbase.auth import PasswordAuthenticator
from couchbase.cluster import Cluster
from couchbase.exceptions import (
    CASMismatchException,
    DocumentNotFoundException,
    PathExistsException,
    TemporaryFailException,
)
from couchbase.options import (
    ClusterOptions,
    ClusterTimeoutOptions,
    MutateInOptions,
    RemoveOptions,
    UpsertMultiOptions,
    UpsertOptions,
)
from couchbase.subdocument import StoreSemantics

from src.config import Settings, get_settings
from src.models import SessionRecord, SessionRefreshResponse, format_utc_iso

FLUSH_SENTINEL_KEY = "__benchmark_flush_sentinel__"


def session_key(session_id: str) -> str:
    """Return the primary KV key for a session document."""
    return f"session:{session_id}"


def user_sessions_key(user_id: int) -> str:
    """Return the secondary KV lookup key tracking a user's active session IDs."""
    return f"user_sessions:{user_id}"


class CouchbaseSessionRepository:
    """Pure Key-Value repository backed by Couchbase Data service."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._cluster: Cluster | None = None
        self._bucket = None
        self._collection = None

    def connect(self, timeout_seconds: float | None = None) -> "CouchbaseSessionRepository":
        """Establish a connection to the Couchbase cluster and open the sessions bucket."""
        if self._collection is not None:
            return self

        timeout = timeout_seconds if timeout_seconds is not None else self.settings.connect_timeout_seconds
        auth = PasswordAuthenticator(
            self.settings.couchbase_username,
            self.settings.couchbase_password,
        )
        cluster = Cluster(
            self.settings.connection_string,
            ClusterOptions(
                auth,
                timeout_options=ClusterTimeoutOptions(
                    connect_timeout=timedelta(seconds=timeout),
                    bootstrap_timeout=timedelta(seconds=timeout),
                ),
            ),
        )
        try:
            cluster.wait_until_ready(timedelta(seconds=timeout))
        except Exception:
            try:
                cluster.close()
            except Exception:
                pass
            raise

        bucket = cluster.bucket(self.settings.couchbase_bucket)
        self._cluster = cluster
        self._bucket = bucket
        self._collection = bucket.default_collection()
        return self

    def close(self) -> None:
        """Close the Couchbase cluster connection."""
        if self._cluster is not None:
            self._cluster.close()
        self._cluster = None
        self._bucket = None
        self._collection = None

    def __enter__(self) -> "CouchbaseSessionRepository":
        return self.connect()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def collection(self):
        """Return the active default collection, connecting lazily if needed."""
        if self._collection is None:
            self.connect()
        return self._collection

    @property
    def cluster(self) -> Cluster:
        """Return the active Cluster instance, connecting lazily if needed."""
        if self._cluster is None:
            self.connect()
        assert self._cluster is not None
        return self._cluster

    def is_healthy(self) -> bool:
        """Ping the KV service to confirm connectivity."""
        try:
            if self._bucket is None:
                self.connect(timeout_seconds=2.0)
            self._bucket.ping()
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Single-session KV CRUD & TTL operations
    # ------------------------------------------------------------------

    def create_session(
        self,
        session: SessionRecord,
        ttl_seconds: int | None = None,
    ) -> SessionRecord:
        """Store a session document with native Couchbase TTL and index it under user_sessions.

        Uses:
          1. `collection.upsert` with native TTL (`expiry=timedelta(seconds=ttl)`).
          2. Sub-Document `mutate_in` with `array_addunique` to atomically register
             `session.session_id` under `user_sessions:<user_id>`.
        """
        ttl = ttl_seconds if ttl_seconds is not None else self.settings.default_session_ttl
        self.collection.upsert(
            session_key(session.session_id),
            session.model_dump(),
            UpsertOptions(expiry=timedelta(seconds=ttl)),
        )
        self._add_session_to_user_index(session.user_id, session.session_id)
        return session

    def bulk_create_sessions(
        self,
        sessions: list[SessionRecord],
        ttl_seconds: int | None = None,
        chunk_size: int | None = None,
    ) -> int:
        """Bulk-insert sessions and their `user_sessions:<user_id>` lookup keys using chunked `upsert_multi`.

        Designed for fast synthetic dataset seeding during benchmarks.
        """
        if not sessions:
            return 0

        ttl = ttl_seconds if ttl_seconds is not None else self.settings.default_session_ttl
        batch_size = chunk_size or self.settings.bulk_chunk_size
        session_opts = UpsertMultiOptions(expiry=timedelta(seconds=ttl))

        user_to_sessions: dict[int, list[str]] = defaultdict(list)

        for start in range(0, len(sessions), batch_size):
            batch = sessions[start : start + batch_size]
            docs = {}
            for s in batch:
                docs[session_key(s.session_id)] = s.model_dump()
                user_to_sessions[s.user_id].append(s.session_id)
            self._upsert_multi_with_retry(docs, session_opts)

        # Populate secondary KV lookup keys (`user_sessions:<user_id>`) in chunks
        user_items = list(user_to_sessions.items())
        for start in range(0, len(user_items), batch_size):
            batch_items = user_items[start : start + batch_size]
            user_docs = {user_sessions_key(uid): sids for uid, sids in batch_items}
            self._upsert_multi_with_retry(user_docs, None)

        return len(sessions)

    def get_session(self, session_id: str) -> SessionRecord | None:
        """Point read (`get`) by primary key `session:<session_id>` (auth validation)."""
        try:
            result = self.collection.get(session_key(session_id))
            return SessionRecord.model_validate(result.content_as[dict])
        except DocumentNotFoundException:
            return None

    def touch_session(
        self,
        session_id: str,
        ttl_seconds: int | None = None,
    ) -> bool:
        """Pure native KV `touch` — resets TTL in metadata without reading or writing JSON."""
        ttl = ttl_seconds if ttl_seconds is not None else self.settings.default_session_ttl
        try:
            self.collection.touch(session_key(session_id), timedelta(seconds=ttl))
            return True
        except DocumentNotFoundException:
            return False

    def refresh_session(
        self,
        session_id: str,
        ttl_seconds: int | None = None,
    ) -> SessionRefreshResponse | None:
        """Refresh a session in ONE single KV round-trip without rewriting the whole document.

        Uses Couchbase Sub-Document `mutate_in` with `expiry=timedelta(seconds=ttl)`:
          - Atomically updates `last_active` and `expires_at` in place inside the JSON value.
          - Resets the key's native Couchbase TTL (equivalent to `touch`) in the same KV packet.
          - Avoids fetching or re-serializing unchanged fields (`user_id`, `ip_address`, `device`, etc.).
        """
        ttl = ttl_seconds if ttl_seconds is not None else self.settings.default_session_ttl
        now = datetime.now(timezone.utc)
        last_active_str = format_utc_iso(now)
        expires_at_str = format_utc_iso(now + timedelta(seconds=ttl))

        try:
            self.collection.mutate_in(
                session_key(session_id),
                [
                    SD.upsert("last_active", last_active_str),
                    SD.upsert("expires_at", expires_at_str),
                ],
                MutateInOptions(expiry=timedelta(seconds=ttl)),
            )
        except DocumentNotFoundException:
            return None

        return SessionRefreshResponse(
            session_id=session_id,
            last_active=last_active_str,
            expires_at=expires_at_str,
            ttl_seconds=ttl,
        )

    def delete_session(self, session_id: str) -> bool:
        """Log out a single session and remove its ID from `user_sessions:<user_id>`.

        Uses Sub-Document `lookup_in` to fetch only `user_id` (not the whole document),
        removes `session:<session_id>`, and atomically cleans up `user_sessions:<user_id>`.
        """
        key = session_key(session_id)
        try:
            lookup = self.collection.lookup_in(key, [SD.get("user_id")])
            user_id = int(lookup.content_as[int](0))
        except DocumentNotFoundException:
            return False

        try:
            self.collection.remove(key)
        except DocumentNotFoundException:
            return False

        self._remove_session_from_user_index(user_id, session_id)
        return True

    # ------------------------------------------------------------------
    # Secondary KV Lookup operations ("Logout All Devices")
    # ------------------------------------------------------------------

    def get_user_sessions(self, user_id: int) -> list[SessionRecord]:
        """Fetch all active sessions for a user via `user_sessions:<user_id>` + `get_multi`.

        Automatically prunes stale session IDs whose primary keys expired via native TTL.
        """
        u_key = user_sessions_key(user_id)
        try:
            index_res = self.collection.get(u_key)
            session_ids: list[str] = index_res.content_as[list]
        except DocumentNotFoundException:
            return []

        if not session_ids:
            return []

        keys = [session_key(sid) for sid in session_ids]
        multi_res = self.collection.get_multi(keys)

        active_sessions: list[SessionRecord] = []
        live_ids: list[str] = []
        stale_found = False

        for sid, s_key in zip(session_ids, keys):
            if s_key in multi_res.results:
                doc = multi_res.results[s_key].content_as[dict]
                active_sessions.append(SessionRecord.model_validate(doc))
                live_ids.append(sid)
            else:
                stale_found = True

        # Lazy cleanup of TTL-expired session IDs from the user's secondary KV index
        if stale_found:
            self._replace_or_remove_user_index(u_key, live_ids, index_res.cas)

        return active_sessions

    def logout_all_devices(self, user_id: int) -> list[str]:
        """Revoke all active sessions for a user using pure KV operations.

        1. `get` `user_sessions:<user_id>` to retrieve the list of session IDs.
        2. `remove_multi` all `session:<session_id>` keys in one batched KV call.
        3. `remove` `user_sessions:<user_id>`.
        """
        u_key = user_sessions_key(user_id)
        try:
            index_res = self.collection.get(u_key)
            session_ids: list[str] = index_res.content_as[list]
        except DocumentNotFoundException:
            return []

        revoked_ids: list[str] = []
        if session_ids:
            keys = [session_key(sid) for sid in session_ids]
            multi_res = self.collection.remove_multi(keys)
            for sid, s_key in zip(session_ids, keys):
                if s_key in multi_res.results:
                    revoked_ids.append(sid)

        try:
            self.collection.remove(u_key)
        except DocumentNotFoundException:
            pass

        return revoked_ids

    # ------------------------------------------------------------------
    # Bucket management for clean benchmark resets
    # ------------------------------------------------------------------

    def flush_all(self, timeout_seconds: float = 30.0) -> None:
        """Flush the entire `sessions` bucket via BucketManager and wait until completely empty."""
        # Write a sentinel key so we can positively verify when the async flush clears KV
        self.collection.upsert(FLUSH_SENTINEL_KEY, {"flushing": True})
        self.cluster.buckets().flush_bucket(self.settings.couchbase_bucket)

        deadline = time.monotonic() + timeout_seconds
        sentinel_gone = False

        while time.monotonic() < deadline:
            if not sentinel_gone:
                try:
                    self.collection.get(FLUSH_SENTINEL_KEY)
                except DocumentNotFoundException:
                    sentinel_gone = True
                except Exception:
                    pass

            if sentinel_gone and self._bucket_item_count() == 0:
                return

            time.sleep(0.2)

        raise TimeoutError(
            f"Bucket '{self.settings.couchbase_bucket}' did not finish flushing within {timeout_seconds}s."
        )

    # ------------------------------------------------------------------
    # Internal KV helpers
    # ------------------------------------------------------------------

    def _add_session_to_user_index(self, user_id: int, session_id: str) -> None:
        """Atomically append `session_id` to `user_sessions:<user_id>` via Sub-Document API."""
        u_key = user_sessions_key(user_id)
        try:
            self.collection.mutate_in(
                u_key,
                [SD.array_addunique("", session_id)],
                MutateInOptions(store_semantics=StoreSemantics.UPSERT),
            )
        except PathExistsException:
            # Session ID is already present in the array
            pass

    def _remove_session_from_user_index(self, user_id: int, session_id: str) -> None:
        """Atomically remove `session_id` from `user_sessions:<user_id>` using CAS + Sub-Document."""
        u_key = user_sessions_key(user_id)
        for _ in range(5):
            try:
                res = self.collection.get(u_key)
            except DocumentNotFoundException:
                return

            ids: list[str] = res.content_as[list]
            try:
                idx = ids.index(session_id)
            except ValueError:
                return

            try:
                if len(ids) == 1:
                    self.collection.remove(u_key, RemoveOptions(cas=res.cas))
                else:
                    self.collection.mutate_in(
                        u_key,
                        [SD.remove(f"[{idx}]")],
                        MutateInOptions(cas=res.cas),
                    )
                return
            except CASMismatchException:
                continue
            except DocumentNotFoundException:
                return

    def _replace_or_remove_user_index(
        self,
        u_key: str,
        live_ids: list[str],
        cas: int,
    ) -> None:
        """Clean up stale entries from `user_sessions:<user_id>` using optimistic CAS."""
        try:
            if not live_ids:
                self.collection.remove(u_key, RemoveOptions(cas=cas))
            else:
                self.collection.replace(u_key, live_ids, cas=cas)
        except (CASMismatchException, DocumentNotFoundException):
            pass

    def _upsert_multi_with_retry(
        self,
        docs: dict[str, object],
        options: UpsertMultiOptions | None,
        max_retries: int = 5,
    ) -> None:
        """Execute `upsert_multi` and retry any transient failures (e.g. temporary backpressure)."""
        pending = docs
        for attempt in range(max_retries):
            res = (
                self.collection.upsert_multi(pending, options)
                if options is not None
                else self.collection.upsert_multi(pending)
            )
            if res.all_ok:
                return

            failed: dict[str, object] = {}
            non_retryable: list[tuple[str, Exception]] = []
            for key, exc in res.exceptions.items():
                if isinstance(exc, TemporaryFailException):
                    failed[key] = pending[key]
                else:
                    non_retryable.append((key, exc))

            if non_retryable:
                first_key, first_exc = non_retryable[0]
                raise RuntimeError(f"upsert_multi failed for key '{first_key}': {first_exc}") from first_exc

            if not failed:
                return

            pending = failed
            time.sleep(0.05 * (attempt + 1))

        raise RuntimeError(f"upsert_multi still had {len(pending)} transient failures after {max_retries} retries.")

    def _bucket_item_count(self) -> int | None:
        """Read `basicStats.itemCount` from Couchbase bucket REST stats endpoint."""
        url = f"{self.settings.rest_base_url}/pools/default/buckets/{self.settings.couchbase_bucket}"
        creds = f"{self.settings.couchbase_username}:{self.settings.couchbase_password}".encode("utf-8")
        auth_header = base64.b64encode(creds).decode("ascii")
        req = urllib.request.Request(url, headers={"Authorization": f"Basic {auth_header}"})
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                return int(payload.get("basicStats", {}).get("itemCount", -1))
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
            return None

    def get_sessions_bulk_sample(self, session_ids: Iterable[str]) -> list[SessionRecord]:
        """Helper to verify multiple sessions via KV `get_multi`."""
        keys = [session_key(sid) for sid in session_ids]
        if not keys:
            return []
        res = self.collection.get_multi(keys)
        return [SessionRecord.model_validate(r.content_as[dict]) for r in res.results.values()]
