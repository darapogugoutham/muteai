"""Shared Redis counter for per-user job creation limits."""

import os
import uuid
from functools import lru_cache
from typing import Any

import redis
from fastapi import HTTPException

_INCREMENT_WITH_EXPIRY = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return count
"""


class JobCreationLimiter:
    def __init__(self, client: Any, *, limit: int = 10, window_seconds: int = 3600):
        self.client = client
        self.limit = limit
        self.window_seconds = window_seconds

    def check(self, user_id: uuid.UUID) -> None:
        key = f"muteai:jobs:create:{user_id}"
        try:
            count = int(
                self.client.eval(_INCREMENT_WITH_EXPIRY, 1, key, self.window_seconds)
            )
            if count > self.limit:
                retry_after = max(1, int(self.client.ttl(key)))
                raise HTTPException(
                    429,
                    "Job creation rate limit exceeded",
                    headers={"Retry-After": str(retry_after)},
                )
        except redis.RedisError as exc:
            raise HTTPException(503, "Rate limit service unavailable") from exc


@lru_cache
def get_rate_limiter() -> JobCreationLimiter:
    url = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
    return JobCreationLimiter(redis.Redis.from_url(url, socket_timeout=2))
