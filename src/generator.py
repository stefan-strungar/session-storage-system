"""Fast synthetic session generator without slow Faker loops.

Produces sessions matching the parity schema shared with the SQL teammate,
with ~50% unique user_ids so users average 2.0 active sessions across devices.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from src.models import SessionRecord, format_utc_iso

DEVICE_POOL: tuple[str, ...] = (
    "Android / Chrome",
    "Android / Samsung Internet",
    "Android / Firefox",
    "iOS / Safari",
    "iOS / Chrome",
    "iOS / Instagram In-App",
    "Windows 11 / Chrome",
    "Windows 11 / Edge",
    "Windows 11 / Firefox",
    "macOS / Safari",
    "macOS / Chrome",
    "macOS / Arc",
    "Linux / Firefox",
    "Linux / Chrome",
    "iPadOS / Safari",
    "Android Tablet / Chrome",
)


def _build_ip_pool(size: int = 1024, seed: int = 1337) -> tuple[str, ...]:
    """Precompute a pool of realistic private/carrier IPv4 strings."""
    rng = random.Random(seed)
    prefixes = ("192.168", "10.24", "172.16", "100.64")
    return tuple(
        f"{prefixes[i % len(prefixes)]}.{rng.randint(0, 255)}.{rng.randint(1, 254)}"
        for i in range(size)
    )


IP_POOL: tuple[str, ...] = _build_ip_pool()


def generate_sessions(
    count: int,
    *,
    ttl_seconds: int = 1800,
    seed: int = 42,
) -> list[SessionRecord]:
    """Generate `count` realistic SessionRecord instances with ~50% unique user IDs.

    Every user_id in `1..max(1, count // 2)` receives at least 1 session, and the
    remaining sessions are randomly distributed across those users, yielding an
    average of ~2.0 active sessions per user with natural variance (1 to 5+ devices).
    """
    if count <= 0:
        return []

    rng = random.Random(seed)
    num_users = max(1, count // 2)

    # Guarantee every user in 1..num_users has at least 1 session, then fill remainder
    user_ids = list(range(1, num_users + 1))
    extra = count - num_users
    if extra > 0:
        user_ids.extend(rng.randint(1, num_users) for _ in range(extra))
    rng.shuffle(user_ids)

    now = datetime.now(timezone.utc)
    created_str = format_utc_iso(now)
    expires_str = format_utc_iso(now + timedelta(seconds=ttl_seconds))

    ip_pool = IP_POOL
    ip_len = len(ip_pool)
    dev_pool = DEVICE_POOL
    dev_len = len(dev_pool)

    # model_construct avoids redundant per-record Pydantic validation overhead at 100k+ scale
    sessions: list[SessionRecord] = [
        SessionRecord.model_construct(
            session_id=str(uuid4()),
            user_id=user_ids[i],
            ip_address=ip_pool[i % ip_len],
            device=dev_pool[i % dev_len],
            created_at=created_str,
            last_active=created_str,
            expires_at=expires_str,
            is_active=True,
        )
        for i in range(count)
    ]
    return sessions
