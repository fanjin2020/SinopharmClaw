"""Distributed Redis-backed failed-login throttle store."""

from __future__ import annotations

import asyncio
import json
import logging
import time

from sinopharm.persistence.login_throttle.base import (
    LoginThrottlePolicy,
    LoginThrottleRecord,
    evaluate_check,
)

logger = logging.getLogger(__name__)
DEFAULT_TTL_SECONDS = 86400


class RedisLoginThrottleStore:
    """Shares per-IP / per-account login lockouts across all Gateway replicas via Redis."""

    def __init__(self, redis_url: str, *, prefix: str = "sc:login_throttle:") -> None:
        import redis  # type: ignore

        self._client = redis.Redis.from_url(redis_url, socket_connect_timeout=1.0, socket_timeout=1.0)
        self._prefix = prefix

    def _key(self, ip: str) -> str:
        return self._prefix + ip

    def _read_sync(self, ip: str) -> LoginThrottleRecord | None:
        raw = self._client.get(self._key(ip))
        if not raw:
            return None
        data = json.loads(raw)
        return LoginThrottleRecord(
            fail_count=int(data.get("fail_count", 0)),
            locked_at=float(data.get("locked_at", 0.0)),
            lock_duration=float(data.get("lock_duration", 0.0)),
        )

    def _write_sync(self, ip: str, record: LoginThrottleRecord, ttl: int) -> None:
        payload = json.dumps(
            {
                "fail_count": record.fail_count,
                "locked_at": record.locked_at,
                "lock_duration": record.lock_duration,
            }
        )
        self._client.setex(self._key(ip), max(60, ttl), payload)

    async def get(self, ip: str) -> LoginThrottleRecord | None:
        return await asyncio.to_thread(self._read_sync, ip)

    async def check(self, ip: str, *, policy: LoginThrottlePolicy, now: float | None = None) -> float:
        snap = await self.get(ip)
        if snap is None:
            return 0.0
        max_attempts, lockout_seconds = await policy()
        current = time.time() if now is None else now
        fresh = await self.get(ip)
        if fresh is None:
            return 0.0
        decision = evaluate_check(fresh, max_attempts=max_attempts, lockout_seconds=lockout_seconds, now=current)
        if decision.discard:
            await self.reset(ip)
        elif decision.commit_duration is not None:
            updated = LoginThrottleRecord(
                fail_count=fresh.fail_count,
                locked_at=fresh.locked_at,
                lock_duration=decision.commit_duration,
            )
            await asyncio.to_thread(self._write_sync, ip, updated, max(DEFAULT_TTL_SECONDS, int(decision.commit_duration) + 300))
        return decision.remaining

    async def record_failure(self, ip: str, *, max_attempts: int, lockout_seconds: float, now: float | None = None) -> LoginThrottleRecord:
        current = time.time() if now is None else now
        existing = await self.get(ip)
        new_count = (existing.fail_count if existing else 0) + 1
        if new_count < max_attempts:
            updated = LoginThrottleRecord(fail_count=new_count, locked_at=0.0, lock_duration=0.0)
        elif existing and existing.locked and current < existing.expires_at:
            updated = LoginThrottleRecord(fail_count=new_count, locked_at=existing.locked_at, lock_duration=existing.lock_duration)
        else:
            updated = LoginThrottleRecord(fail_count=new_count, locked_at=current, lock_duration=lockout_seconds)
        await asyncio.to_thread(self._write_sync, ip, updated, max(DEFAULT_TTL_SECONDS, int(lockout_seconds) + 300))
        return updated

    async def reset(self, ip: str) -> None:
        await asyncio.to_thread(self._client.delete, self._key(ip))
