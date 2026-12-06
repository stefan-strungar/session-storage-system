"""Unified direct-repository benchmark suite for Couchbase KV (NoSQL) and PostgreSQL (SQL).

STRICT BENCHMARKING RULE:
  Imports and invokes repository classes directly — completely bypassing HTTP/FastAPI
  so HTTP serialization overhead never contaminates database latency measurements.

Usage:
  # Run Couchbase KV benchmarks (default):
  uv run python -m src.benchmark --engine nosql

  # Run PostgreSQL benchmarks (indexed / unindexed / async / all):
  uv run python -m src.benchmark --engine sql --sql-mode indexed
  uv run python -m src.benchmark --engine sql --sql-mode unindexed
  uv run python -m src.benchmark --engine sql --sql-mode all

  # Run both Couchbase KV and PostgreSQL back-to-back on the same machine:
  uv run python -m src.benchmark --engine all
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from src.config import Settings, get_settings
from src.generator import generate_sessions
from src.models import SessionRecord, format_utc_iso
from src.repositories import (
    CouchbaseSessionRepository,
    PostgresSessionRepository,
    SessionRepositoryProtocol,
)

DEFAULT_SCALES = [1_000, 10_000, 100_000]
DEFAULT_ITERATIONS = 1_000
WARMUP_ITERATIONS = 50
RESULTS_DIR = Path("results")


@dataclass(frozen=True)
class SqlBenchmarkMode:
    """Configuration for a PostgreSQL benchmark variant."""

    key: str
    system_label: str
    indexed: bool
    synchronous_commit: bool
    durability_label: str
    file_stem: str


SQL_MODES: dict[str, SqlBenchmarkMode] = {
    "indexed": SqlBenchmarkMode(
        key="indexed",
        system_label="PostgreSQL 16 (Indexed)",
        indexed=True,
        synchronous_commit=True,
        durability_label="synchronous_commit=on (PostgreSQL default)",
        file_stem="sql_benchmarks",
    ),
    "unindexed": SqlBenchmarkMode(
        key="unindexed",
        system_label="PostgreSQL 16 (Unindexed / PK-only)",
        indexed=False,
        synchronous_commit=True,
        durability_label="synchronous_commit=on (PostgreSQL default)",
        file_stem="sql_benchmarks_unindexed",
    ),
    "async": SqlBenchmarkMode(
        key="async",
        system_label="PostgreSQL 16 (Indexed, Async WAL)",
        indexed=True,
        synchronous_commit=False,
        durability_label="synchronous_commit=off (async WAL)",
        file_stem="sql_benchmarks_async",
    ),
}


def summarize_latencies_ms(samples_ms: list[float]) -> dict[str, float]:
    """Compute mean, p50, p95, and p99 latencies in milliseconds."""
    arr = np.asarray(samples_ms, dtype=np.float64)
    return {
        "mean_ms": round(float(np.mean(arr)), 4),
        "p50_ms": round(float(np.percentile(arr, 50)), 4),
        "p95_ms": round(float(np.percentile(arr, 95)), 4),
        "p99_ms": round(float(np.percentile(arr, 99)), 4),
    }


def benchmark_scale(
    repo: SessionRepositoryProtocol,
    *,
    system_label: str,
    dataset_size: int,
    iterations: int,
    ttl_seconds: int,
    seed: int = 42,
) -> dict[str, Any]:
    """Run the identical benchmark protocol for a single dataset size against any repository."""
    print(f"\n{'=' * 72}")
    print(f"[{system_label}] Dataset size: {dataset_size:,} sessions ({iterations:,} timed ops each)")
    print(f"{'=' * 72}")

    # 1. Clean reset before each scale
    print("  [1/6] Resetting storage cleanly (`flush_all`)...")
    repo.flush_all()

    # 2. Synthetic generation + timed Bulk Insert
    print(f"  [2/6] Generating and bulk-inserting {dataset_size:,} sessions...")
    sessions = generate_sessions(dataset_size, ttl_seconds=ttl_seconds, seed=seed)
    t0 = time.perf_counter()
    inserted = repo.bulk_create_sessions(sessions, ttl_seconds=ttl_seconds)
    bulk_elapsed = time.perf_counter() - t0
    bulk_throughput = inserted / bulk_elapsed
    print(
        f"        Bulk insert complete: {inserted:,} sessions in {bulk_elapsed:.3f}s "
        f"({bulk_throughput:,.1f} sessions/sec)"
    )

    rng = random.Random(seed + dataset_size)
    all_session_ids = [s.session_id for s in sessions]
    user_to_sids: dict[int, list[str]] = defaultdict(list)
    for s in sessions:
        user_to_sids[s.user_id].append(s.session_id)
    all_user_ids = list(user_to_sids.keys())

    # Brief warmup on random point reads
    warmup_ids = [rng.choice(all_session_ids) for _ in range(min(WARMUP_ITERATIONS, len(all_session_ids)))]
    for sid in warmup_ids:
        repo.get_session(sid)

    # 3. Point Read / Validate
    print(f"  [3/6] Timing {iterations:,} Point Reads...")
    read_targets = [rng.choice(all_session_ids) for _ in range(iterations)]
    read_latencies: list[float] = []
    for sid in read_targets:
        start = time.perf_counter()
        res = repo.get_session(sid)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if res is None:
            raise RuntimeError(f"Expected existing session '{sid}' during point_read benchmark.")
        read_latencies.append(elapsed_ms)
    read_stats = summarize_latencies_ms(read_latencies)
    print(
        f"        Point Read:      mean={read_stats['mean_ms']:.3f}ms  "
        f"p50={read_stats['p50_ms']:.3f}ms  p95={read_stats['p95_ms']:.3f}ms  p99={read_stats['p99_ms']:.3f}ms"
    )

    # 4. Session Refresh
    print(f"  [4/6] Timing {iterations:,} Session Refreshes...")
    refresh_targets = [rng.choice(all_session_ids) for _ in range(iterations)]
    refresh_latencies: list[float] = []
    for sid in refresh_targets:
        start = time.perf_counter()
        res = repo.refresh_session(sid, ttl_seconds=ttl_seconds)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if res is None:
            raise RuntimeError(f"Expected existing session '{sid}' during session_refresh benchmark.")
        refresh_latencies.append(elapsed_ms)
    refresh_stats = summarize_latencies_ms(refresh_latencies)
    print(
        f"        Session Refresh: mean={refresh_stats['mean_ms']:.3f}ms  "
        f"p50={refresh_stats['p50_ms']:.3f}ms  p95={refresh_stats['p95_ms']:.3f}ms  p99={refresh_stats['p99_ms']:.3f}ms"
    )

    # 5. Single Logout (reserving logout_all_devices targets when unique_users >= 2 * iterations)
    reserved_logout_all_users: set[int] = set()
    if len(all_user_ids) >= iterations * 2:
        reserved_logout_all_users = set(rng.sample(all_user_ids, iterations))
        eligible_for_single_logout = [
            s.session_id for s in sessions if s.user_id not in reserved_logout_all_users
        ]
    else:
        eligible_for_single_logout = all_session_ids

    single_logout_targets = rng.sample(
        eligible_for_single_logout,
        min(iterations, len(eligible_for_single_logout)),
    )
    print(f"  [5/6] Timing {len(single_logout_targets):,} Single Logouts...")
    single_logout_latencies: list[float] = []
    for sid in single_logout_targets:
        start = time.perf_counter()
        deleted = repo.delete_session(sid)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if not deleted:
            raise RuntimeError(f"Expected existing session '{sid}' during single_logout benchmark.")
        single_logout_latencies.append(elapsed_ms)
    single_logout_stats = summarize_latencies_ms(single_logout_latencies)
    print(
        f"        Single Logout:   mean={single_logout_stats['mean_ms']:.3f}ms  "
        f"p50={single_logout_stats['p50_ms']:.3f}ms  p95={single_logout_stats['p95_ms']:.3f}ms  "
        f"p99={single_logout_stats['p99_ms']:.3f}ms"
    )

    # 6. Logout All Devices
    print(f"  [6/6] Timing {iterations:,} Logout All Devices operations...")
    logout_all_latencies: list[float] = []
    if reserved_logout_all_users:
        logout_all_targets = list(reserved_logout_all_users)
        rng.shuffle(logout_all_targets)
        for uid in logout_all_targets:
            start = time.perf_counter()
            revoked = repo.logout_all_devices(uid)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            if not revoked:
                raise RuntimeError(f"Expected active sessions for user {uid} during logout_all_devices.")
            logout_all_latencies.append(elapsed_ms)
    else:
        # At small scales (e.g., 1,000 sessions = 500 unique users), re-seed untimed between
        # passes so every single timed iteration operates on real active sessions at target scale.
        remaining = iterations
        pass_idx = 0
        while remaining > 0:
            pass_idx += 1
            repo.flush_all()
            pass_sessions = generate_sessions(
                dataset_size,
                ttl_seconds=ttl_seconds,
                seed=seed + 10_000 + pass_idx,
            )
            repo.bulk_create_sessions(pass_sessions, ttl_seconds=ttl_seconds)
            pass_users = list({s.user_id for s in pass_sessions})
            rng.shuffle(pass_users)
            batch_users = pass_users[:remaining]
            for uid in batch_users:
                start = time.perf_counter()
                revoked = repo.logout_all_devices(uid)
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                if not revoked:
                    raise RuntimeError(f"Expected active sessions for user {uid} during logout_all_devices.")
                logout_all_latencies.append(elapsed_ms)
            remaining -= len(batch_users)

    logout_all_stats = summarize_latencies_ms(logout_all_latencies)
    print(
        f"        Logout All Dev:  mean={logout_all_stats['mean_ms']:.3f}ms  "
        f"p50={logout_all_stats['p50_ms']:.3f}ms  p95={logout_all_stats['p95_ms']:.3f}ms  "
        f"p99={logout_all_stats['p99_ms']:.3f}ms"
    )

    return {
        "dataset_size": dataset_size,
        "bulk_insert": {
            "total_seconds": round(bulk_elapsed, 4),
            "throughput_ops_sec": round(bulk_throughput, 2),
        },
        "operations": {
            "point_read": read_stats,
            "session_refresh": refresh_stats,
            "single_logout": single_logout_stats,
            "logout_all_devices": logout_all_stats,
        },
    }


def run_nosql_ttl_verification(
    repo: CouchbaseSessionRepository,
    ttl_seconds: int = 2,
    wait_seconds: int = 3,
) -> dict[str, Any]:
    """Verify native Couchbase TTL expiration without any cleanup query."""
    print(f"\n{'=' * 72}")
    print(f"Running Couchbase Native TTL Expiration Verification (TTL={ttl_seconds}s, sleep={wait_seconds}s)")
    print(f"{'=' * 72}")

    test_session = SessionRecord.new(
        user_id=999_999,
        ip_address="192.168.1.99",
        device="TTL-Verification / Python",
        ttl_seconds=ttl_seconds,
    )
    repo.create_session(test_session, ttl_seconds=ttl_seconds)

    immediate_record = repo.get_session(test_session.session_id)
    immediate_found = immediate_record is not None
    print(f"  Immediate read (`get`): found={immediate_found} (session_id={test_session.session_id})")

    time.sleep(wait_seconds)

    post_expiry_record = repo.get_session(test_session.session_id)
    post_expiry_found = post_expiry_record is not None
    expired_automatically = immediate_found and not post_expiry_found
    print(
        f"  After {wait_seconds}s sleep (`get`): found={post_expiry_found} "
        f"-> expired_automatically={expired_automatically}"
    )

    # Clean up the secondary index entry lazily via get_user_sessions
    remaining_for_user = repo.get_user_sessions(test_session.user_id)
    print(f"  Secondary index lazy cleanup verified: active sessions remaining={len(remaining_for_user)}")

    if not expired_automatically:
        raise RuntimeError("Native TTL verification failed: session did not expire as expected.")

    return {
        "ttl_seconds": ttl_seconds,
        "wait_seconds": wait_seconds,
        "immediate_read_found": immediate_found,
        "post_expiry_read_found": post_expiry_found,
        "expired_automatically": expired_automatically,
        "cleanup_query_required": False,
    }


def run_sql_expiry_verification(
    repo: PostgresSessionRepository,
    ttl_seconds: int = 2,
    wait_seconds: int = 3,
) -> dict[str, Any]:
    """Verify SQL query-time expiry filtering and optional expired-row purge sweep."""
    print(f"\n{'=' * 72}")
    print(f"Running PostgreSQL Expiration Verification (TTL={ttl_seconds}s, sleep={wait_seconds}s)")
    print(f"{'=' * 72}")

    test_session = SessionRecord.new(
        user_id=999_999,
        ip_address="192.168.1.99",
        device="TTL-Verification / Python",
        ttl_seconds=ttl_seconds,
    )
    repo.create_session(test_session, ttl_seconds=ttl_seconds)

    immediate_found = repo.get_session(test_session.session_id) is not None
    print(f"  Immediate read: found={immediate_found} (session_id={test_session.session_id})")

    time.sleep(wait_seconds)

    post_expiry_found = repo.get_session(test_session.session_id) is not None
    filtered_on_read = immediate_found and not post_expiry_found
    print(f"  After {wait_seconds}s sleep: found={post_expiry_found} -> filtered_on_read={filtered_on_read}")

    purge_ms: float | None = None
    purged_rows: int | None = None
    try:
        t0 = time.perf_counter()
        purged_rows = repo.purge_expired_sessions()
        purge_ms = round((time.perf_counter() - t0) * 1000.0, 4)
        print(f"  Explicit purge sweep (`DELETE WHERE expires_at <= NOW()`): deleted={purged_rows} in {purge_ms:.3f}ms")
    except NotImplementedError:
        print("  Note: `purge_expired_sessions()` not implemented; skipping explicit sweep timing.")

    if not filtered_on_read:
        raise RuntimeError("SQL expiry verification failed: expired session was still returned by `get_session`.")

    return {
        "ttl_seconds": ttl_seconds,
        "wait_seconds": wait_seconds,
        "immediate_read_found": immediate_found,
        "post_expiry_read_found": post_expiry_found,
        "expired_automatically": False,
        "cleanup_query_required": True,
        "purge_sweep_ms": purge_ms,
        "purged_rows": purged_rows,
    }


def save_results(payload: dict[str, Any], *, file_stem: str) -> None:
    """Persist structured benchmark metrics to `results/<file_stem>.json` and `.csv`."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = RESULTS_DIR / f"{file_stem}.json"
    csv_path = RESULTS_DIR / f"{file_stem}.csv"

    with json_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"\nSaved JSON metrics to {json_path}")

    fieldnames = [
        "engine",
        "system",
        "dataset_size",
        "operation",
        "mean_ms",
        "p50_ms",
        "p95_ms",
        "p99_ms",
        "total_seconds",
        "throughput_ops_sec",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for scale_entry in payload["scales"]:
            size = scale_entry["dataset_size"]
            bulk = scale_entry["bulk_insert"]
            writer.writerow(
                {
                    "engine": payload["engine"],
                    "system": payload["system"],
                    "dataset_size": size,
                    "operation": "bulk_insert",
                    "mean_ms": "",
                    "p50_ms": "",
                    "p95_ms": "",
                    "p99_ms": "",
                    "total_seconds": bulk["total_seconds"],
                    "throughput_ops_sec": bulk["throughput_ops_sec"],
                }
            )
            for op_name, stats in scale_entry["operations"].items():
                writer.writerow(
                    {
                        "engine": payload["engine"],
                        "system": payload["system"],
                        "dataset_size": size,
                        "operation": op_name,
                        "mean_ms": stats["mean_ms"],
                        "p50_ms": stats["p50_ms"],
                        "p95_ms": stats["p95_ms"],
                        "p99_ms": stats["p99_ms"],
                        "total_seconds": "",
                        "throughput_ops_sec": "",
                    }
                )
    print(f"Saved CSV metrics to {csv_path}")


def run_nosql_benchmarks(
    settings: Settings,
    *,
    scales: list[int],
    iterations: int,
    seed: int,
) -> None:
    """Execute the full Couchbase KV benchmark suite and save results."""
    system_label = "Couchbase KV (Community Edition)"
    with CouchbaseSessionRepository(settings) as repo:
        scale_results = [
            benchmark_scale(
                repo,
                system_label=system_label,
                dataset_size=scale,
                iterations=iterations,
                ttl_seconds=settings.default_session_ttl,
                seed=seed,
            )
            for scale in scales
        ]
        ttl_result = run_nosql_ttl_verification(repo=repo, ttl_seconds=2, wait_seconds=3)

    payload: dict[str, Any] = {
        "system": system_label,
        "engine": "nosql",
        "bulk_insert_method": f"upsert_multi_chunk_{settings.bulk_chunk_size}",
        "durability": "memory-first async persistence (Couchbase default)",
        "timestamp_utc": format_utc_iso(datetime.now(timezone.utc)),
        "iterations_per_op": iterations,
        "scales": scale_results,
        "ttl_verification": ttl_result,
    }
    save_results(payload, file_stem="nosql_benchmarks")


def run_sql_benchmarks(
    settings: Settings,
    *,
    mode: SqlBenchmarkMode,
    scales: list[int],
    iterations: int,
    seed: int,
) -> None:
    """Execute the full PostgreSQL benchmark suite for one index/durability mode."""
    with PostgresSessionRepository(
        settings,
        indexed=mode.indexed,
        synchronous_commit=mode.synchronous_commit,
    ) as repo:
        repo.setup_schema(indexed=mode.indexed)
        scale_results = [
            benchmark_scale(
                repo,
                system_label=mode.system_label,
                dataset_size=scale,
                iterations=iterations,
                ttl_seconds=settings.default_session_ttl,
                seed=seed,
            )
            for scale in scales
        ]
        expiry_result = run_sql_expiry_verification(repo=repo, ttl_seconds=2, wait_seconds=3)

    payload: dict[str, Any] = {
        "system": mode.system_label,
        "engine": "sql",
        "bulk_insert_method": f"batched_insert_{settings.bulk_chunk_size}",
        "durability": mode.durability_label,
        "timestamp_utc": format_utc_iso(datetime.now(timezone.utc)),
        "iterations_per_op": iterations,
        "scales": scale_results,
        "ttl_verification": expiry_result,
    }
    save_results(payload, file_stem=mode.file_stem)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run direct-repository benchmarks for Couchbase KV (NoSQL) and/or PostgreSQL (SQL)."
    )
    parser.add_argument(
        "--engine",
        choices=("nosql", "sql", "all"),
        default="nosql",
        help="Which storage engine to benchmark (default: nosql).",
    )
    parser.add_argument(
        "--sql-mode",
        choices=("indexed", "unindexed", "async", "all"),
        default="indexed",
        help="PostgreSQL index/durability mode when --engine is sql or all (default: indexed).",
    )
    parser.add_argument(
        "--scales",
        type=int,
        nargs="+",
        default=DEFAULT_SCALES,
        help="Dataset sizes to benchmark (default: 1000 10000 100000).",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=DEFAULT_ITERATIONS,
        help="Timed iterations per single-key operation (default: 1000).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic RNG seed (default: 42).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    settings = get_settings()

    if args.engine in ("nosql", "all"):
        run_nosql_benchmarks(
            settings,
            scales=args.scales,
            iterations=args.iterations,
            seed=args.seed,
        )

    if args.engine in ("sql", "all"):
        modes = list(SQL_MODES.values()) if args.sql_mode == "all" else [SQL_MODES[args.sql_mode]]
        for mode in modes:
            run_sql_benchmarks(
                settings,
                mode=mode,
                scales=args.scales,
                iterations=args.iterations,
                seed=args.seed,
            )

    print("\nBenchmark suite completed successfully.")


if __name__ == "__main__":
    main()
