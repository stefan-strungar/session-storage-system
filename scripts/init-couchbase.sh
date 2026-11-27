#!/usr/bin/env bash
set -euo pipefail

CB_HOST="${COUCHBASE_HOST:-couchbase}"
CB_USER="${COUCHBASE_USERNAME:-Administrator}"
CB_PASS="${COUCHBASE_PASSWORD:-password123}"
CB_BUCKET="${COUCHBASE_BUCKET:-sessions}"
CB_RAM_QUOTA="${COUCHBASE_RAM_QUOTA:-512}"
CB_URL="http://${CB_HOST}:8091"

echo "[couchbase-init] Waiting for Couchbase REST API at ${CB_URL}..."
for attempt in $(seq 1 60); do
  HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' "${CB_URL}/pools" || echo "000")"
  if [ "${HTTP_CODE}" = "200" ] || [ "${HTTP_CODE}" = "401" ]; then
    echo "[couchbase-init] Couchbase REST API is reachable (HTTP ${HTTP_CODE})."
    break
  fi
  if [ "${attempt}" -eq 60 ]; then
    echo "[couchbase-init] ERROR: Timed out waiting for Couchbase at ${CB_URL}." >&2
    exit 1
  fi
  sleep 2
done

# Check idempotently if cluster is already initialized
if couchbase-cli server-list \
  -c "${CB_HOST}:8091" \
  -u "${CB_USER}" \
  -p "${CB_PASS}" >/dev/null 2>&1; then
  echo "[couchbase-init] Cluster is already initialized. Skipping cluster-init."
else
  echo "[couchbase-init] Initializing single-node Data (KV-only) cluster (${CB_RAM_QUOTA} MB RAM)..."
  couchbase-cli cluster-init \
    -c "${CB_HOST}:8091" \
    --cluster-username "${CB_USER}" \
    --cluster-password "${CB_PASS}" \
    --services data \
    --cluster-ramsize "${CB_RAM_QUOTA}" \
    --cluster-name "sessions-kv-cluster"
  echo "[couchbase-init] Cluster initialized successfully."
fi

# Check idempotently if bucket already exists
if curl -sf -u "${CB_USER}:${CB_PASS}" "${CB_URL}/pools/default/buckets/${CB_BUCKET}" >/dev/null 2>&1; then
  echo "[couchbase-init] Bucket '${CB_BUCKET}' already exists. Ensuring flush is enabled..."
  couchbase-cli bucket-edit \
    -c "${CB_HOST}:8091" \
    -u "${CB_USER}" \
    -p "${CB_PASS}" \
    --bucket "${CB_BUCKET}" \
    --enable-flush 1 >/dev/null
else
  echo "[couchbase-init] Creating bucket '${CB_BUCKET}' (${CB_RAM_QUOTA} MB, flush enabled)..."
  couchbase-cli bucket-create \
    -c "${CB_HOST}:8091" \
    -u "${CB_USER}" \
    -p "${CB_PASS}" \
    --bucket "${CB_BUCKET}" \
    --bucket-type couchbase \
    --storage-backend couchstore \
    --bucket-ramsize "${CB_RAM_QUOTA}" \
    --bucket-replica 0 \
    --enable-flush 1 \
    --wait
  echo "[couchbase-init] Bucket '${CB_BUCKET}' created successfully."
fi

# Wait until bucket reports healthy
echo "[couchbase-init] Verifying bucket '${CB_BUCKET}' is healthy..."
for attempt in $(seq 1 30); do
  STATUS_JSON="$(curl -sf -u "${CB_USER}:${CB_PASS}" "${CB_URL}/pools/default/buckets/${CB_BUCKET}" || true)"
  if echo "${STATUS_JSON}" | grep -q '"status":"healthy"'; then
    echo "[couchbase-init] Bucket '${CB_BUCKET}' is healthy and ready!"
    exit 0
  fi
  sleep 1
done

echo "[couchbase-init] WARNING: Bucket created but did not report healthy within 30s." >&2
exit 1
