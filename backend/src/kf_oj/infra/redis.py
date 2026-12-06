"""Optional Redis transport for public projections, rate limits and short leases."""

import asyncio
import logging
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from hashlib import sha256
from math import ceil
from random import randint
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from kf_oj.core.settings import Settings

logger = logging.getLogger(__name__)
RedisStatus = Literal["disabled", "connected", "degraded"]

_SLIDING_WINDOW = """
local clock = redis.call('TIME')
local now = clock[1] * 1000 + math.floor(clock[2] / 1000)
local window = tonumber(ARGV[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then
    local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
    return math.ceil((tonumber(oldest[2]) + window - now) / 1000)
end
redis.call('ZADD', KEYS[1], now, ARGV[3])
redis.call('PEXPIRE', KEYS[1], window)
return 0
"""

_RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


class RateLimitExceeded(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__("request rate limit reached")


class RedisServices:
    def __init__(self, settings: Settings):
        url = settings.redis_url.get_secret_value()
        self._prefix = settings.redis_key_prefix
        self._timeout = settings.redis_connect_timeout_ms / 1000
        self._client: Redis | None = None
        self._retry_at: float | None = None
        self._probing = False
        self._status: RedisStatus = "degraded" if url else "disabled"
        self._windows: dict[tuple[str, int], OrderedDict[str, deque[float]]] = {}
        self._cache: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
        if url:
            try:
                self._client = Redis.from_url(
                    url,
                    socket_connect_timeout=self._timeout,
                    socket_timeout=self._timeout,
                    max_connections=32,
                    retry=Retry(NoBackoff(), 0),
                )
            except (TypeError, ValueError):
                logger.warning("Invalid Redis configuration; using local mode")

    async def _run[T](self, call: Callable[[Redis], Awaitable[T]]) -> T | None:
        if self._client is None:
            return None
        probing = self._retry_at is not None
        if probing:
            if self._probing or monotonic() < self._retry_at:
                return None
            self._probing = True
        try:
            async with asyncio.timeout(self._timeout):
                result = await call(self._client)
        except (RedisError, OSError, TimeoutError, ValueError):
            if self._retry_at is None:
                logger.warning("Redis unavailable; using local mode")
            self._retry_at = monotonic() + 5
            self._status = "degraded"
            return None
        else:
            if probing or self._retry_at is None:
                self._retry_at = None
                self._status = "connected"
            return result
        finally:
            if probing:
                self._probing = False

    async def judge_heartbeat(self, node_id: UUID, telemetry: str, *, ttl: int) -> None:
        key = f"{self._prefix}judge:heartbeat:{node_id}"
        await self._run(lambda client: client.set(key, telemetry, ex=ttl))

    async def health(self) -> RedisStatus:
        await self._run(lambda client: client.ping())
        return self._status

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def public_value[T: BaseModel](
        self,
        scope: str,
        revision: str,
        model: type[T],
        load: Callable[[], Awaitable[T]],
        *,
        ttl: int,
        variant: str = "",
    ) -> T:
        """A committed revision makes earlier entries unreachable, including after outages."""
        digest = sha256(f"{revision}\0{variant}".encode()).hexdigest()
        key = f"{self._prefix}cache:v1:{scope}:{digest}"

        async def lookup(client):
            return (await client.get(key),)

        lookup_result = await self._run(lookup)
        local = lookup_result is None
        payload = None if local else lookup_result[0]
        if local and (entry := self._cache.get(key)) is not None:
            if entry[0] > monotonic():
                self._cache.move_to_end(key)
                payload = entry[1]
            else:
                del self._cache[key]
        if payload is not None:
            try:
                return model.model_validate_json(payload)
            except ValidationError:
                pass

        value = await load()
        payload = value.model_dump_json().encode()
        if len(payload) <= 1024 * 1024:
            expires = ttl + randint(0, min(15, ttl // 5))
            stored = await self._run(lambda client: client.set(key, payload, ex=expires))
            if stored is None:
                self._cache[key] = (monotonic() + expires, payload)
                self._cache.move_to_end(key)
                if len(self._cache) > 64:
                    self._cache.popitem(last=False)
        return value

    async def retry_after(self, scope: str, subject: str, *, limit: int, seconds: int) -> int:
        """Return a retry delay in seconds, or zero for an admitted request."""
        subject_key = sha256(subject.encode()).hexdigest()
        key = f"{self._prefix}rate:{scope}:{subject_key}"
        delay = await self._run(
            lambda client: client.eval(_SLIDING_WINDOW, 1, key, seconds * 1000, limit, uuid4().hex)
        )
        if delay is not None:
            return int(delay)

        now = monotonic()
        cutoff = now - seconds
        buckets = self._windows.setdefault((scope, seconds), OrderedDict())
        while buckets and next(iter(buckets.values()))[-1] <= cutoff:
            buckets.popitem(last=False)
        if subject_key not in buckets and len(buckets) >= 4096:
            return max(1, ceil(next(iter(buckets.values()))[-1] - cutoff))
        hits = buckets.setdefault(subject_key, deque())
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= limit:
            return max(1, ceil(hits[0] - cutoff))
        hits.append(now)
        buckets.move_to_end(subject_key)
        return 0

    async def require_budget(self, scope: str, subject: str, *, limit: int, seconds: int) -> None:
        if delay := await self.retry_after(scope, subject, limit=limit, seconds=seconds):
            raise RateLimitExceeded(delay)

    @asynccontextmanager
    async def lease(self, name: str, *, milliseconds: int):
        """Skip work on contention. Database coordination remains authoritative on failure."""
        key = f"{self._prefix}lock:{name}"
        token = uuid4().hex

        async def acquire(client):
            return bool(await client.set(key, token, nx=True, px=milliseconds))

        acquired = await self._run(acquire)
        try:
            yield acquired is not False
        finally:
            if acquired:
                await self._run(lambda client: client.eval(_RELEASE, 1, key, token))
