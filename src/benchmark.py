"""Direct-repository benchmark suite for Couchbase KV Session Storage.

STRICT BENCHMARKING RULE:
  Imports and invokes `SessionRepository` directly — completely bypassing HTTP/FastAPI
  so HTTP serialization overhead never contaminates database latency measurements.

Usage:
  uv run python -m src.benchmark
  uv run python -m src.benchmark --scales 1000 10000 100000 --iterations 1000
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from src.config import get_settings
from src.generator import generate_sessions
from src.models import SessionRecord, format_utc_iso
from src.repository import SessionRepository

DEFAULT_SCALES = [1_000, 10_000, 100_000]
DEFAULT_ITERATIONS = 1_000
WARMUP_ITERATIONS = 50
RESULTS_DIR = Path("results")
JSON_OUTPUT_PATH = RESULTS_DIR / "nosql_benchmarks.json"
CSV_OUTPUT_PATH = RESULTS_DIR / "nosql_benchmarks.csv"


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
    repo: SessionRepository,
    dataset_size: int,
    iterations: int,
    ttl_seconds: int,
    seed: int = 42,
) -> dict[str, Any]:
    """Run the full benchmark suite for a single dataset size."""
    print(f"\n{'=' * 72}")
    print(f"Benchmarking dataset size: {dataset_size:,} sessions ({iterations:,} timed ops each)")
    print(f"{'=' * 72}")

    # 1. Clean flush before each scale
    print("  [1/6] Flushing bucket cleanly...")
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

    # 3. Point Read / Validate (`get`)
    print(f"  [3/6] Timing {iterations:,} Point Reads (`get`)...")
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

    # 4. Session Refresh (`mutate_in` sub-doc + native TTL reset in 1 KV round-trip)
    print(f"  [4/6] Timing {iterations:,} Session Refreshes (Sub-Doc `mutate_in` + TTL reset)...")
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

    # 5. Single Logout (`remove` + user index cleanup)
    # If we have enough distinct users to keep logout_all_devices targets untouched, reserve them.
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
    print(f"  [5/6] Timing {len(single_logout_targets):,} Single Logouts (`remove` + user index cleanup)...")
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

    # 6. Logout All Devices (`user_sessions:<id>` lookup + `remove_multi` + index remove)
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


def run_ttl_verification(repo: SessionRepository, ttl_seconds: int = 2, wait_seconds: int = 3) -> dict[str, Any]:
    """Verify native Couchbase TTL expiration without any cleanup query."""
    print(f"\n{'=' * 72}")
    print(f"Running Standalone Native TTL Expiration Verification (TTL={ttl_seconds}s, sleep={wait_seconds}s)")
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
    print(f"  After {wait_seconds}s sleep (`get`): found={post_expiry_found} -> expired_automatically={expired_automatically}")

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


def save_results(payload: dict[str, Any]) -> None:
    """Persist structured benchmark metrics to JSON and CSV."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    with JSON_OUTPUT_PATH.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"\nSaved JSON metrics to {JSON_OUTPUT_PATH}")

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
    with CSV_OUTPUT_PATH.open("w", encoding="utf-8", newline="") as f:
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
    print(f"Saved CSV metrics to {CSV_OUTPUT_PATH}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Couchbase KV session storage benchmarks.")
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

    with SessionRepository(settings) as repo:
        scale_results = [
            benchmark_scale(
                repo=repo,
                dataset_size=scale,
                iterations=args.iterations,
                ttl_seconds=settings.default_session_ttl,
                seed=args.seed,
            )
            for scale in args.scales
        ]
        ttl_result = run_ttl_verification(repo=repo, ttl_seconds=2, wait_seconds=3)

    payload: dict[str, Any] = {
        "system": "Couchbase KV (Community Edition)",
        "engine": "nosql",
        "bulk_insert_method": f"upsert_multi_chunk_{settings.bulk_chunk_size}",
        "durability": "memory-first async persistence (Couchbase default)",
        "timestamp_utc": format_utc_iso(datetime.now(timezone.utc)),
        "iterations_per_op": args.iterations,
        "scales": scale_results,
        "ttl_verification": ttl_result,
    }
    save_results(payload)
    print("\nBenchmark suite completed successfully.")


if __name__ == "__main__":
    main()
