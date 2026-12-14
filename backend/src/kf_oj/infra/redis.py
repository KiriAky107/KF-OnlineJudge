"""Optional Redis transport for public projections, rate limits and short leases."""

import asyncio
import logging
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
from math import ceil
from random import randint
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel
from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kf_oj.contracts.observability import RedisMetrics
from kf_oj.core.settings import Settings
from kf_oj.infra.cache_revisions import REVISION_TTL, PublicProjection, cache_revision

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

_CLAIM_REVISION = """
local current = redis.call('GET', KEYS[1])
if current then
    return current
end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
return ARGV[1]
"""

_FILL_REVISION = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('SET', KEYS[1], ARGV[2], 'KEEPTTL')
end
"""


class RateLimitExceeded(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__("request rate limit reached")


class RedisServices:
    def __init__(self, settings: Settings):
        url = settings.redis_url.get_secret_value()
        self.budget_sessions: async_sessionmaker[AsyncSession] | None = None
        self._prefix = settings.redis_key_prefix
        self._timeout = settings.redis_connect_timeout_ms / 1000
        self._client: Redis | None = None
        self._retry_at: float | None = None
        self._probing = False
        self._status: RedisStatus = "degraded" if url else "disabled"
        self._windows: dict[tuple[str, int], OrderedDict[str, deque[float]]] = {}
        self._cache: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
        self._revision_locks = tuple(asyncio.Lock() for _ in range(64))
        self._projection_locks = tuple(asyncio.Lock() for _ in range(64))
        self._revision_listener_ready = True
        self._public_cache_resume_at = 0.0
        if url:
            try:
                pool = BlockingConnectionPool.from_url(
                    url,
                    socket_connect_timeout=self._timeout,
                    socket_timeout=self._timeout,
                    timeout=self._timeout,
                    max_connections=32,
                    retry=Retry(NoBackoff(), 0),
                )
                self._client = Redis.from_pool(pool)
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

    async def metrics(self) -> RedisMetrics:
        if self._client is None:
            return RedisMetrics(connected=False, status=self._status)
        try:
            async with (
                asyncio.timeout(self._timeout),
                self._client.pipeline(transaction=False) as pipe,
            ):
                stats, memory, clients, server = await (
                    pipe.info("stats").info("memory").info("clients").info("server").execute()
                )
        except (RedisError, OSError, TimeoutError):
            # INFO can be restricted separately from normal cache commands.
            return RedisMetrics(connected=False, status="degraded")
        hits = stats.get("keyspace_hits")
        misses = stats.get("keyspace_misses")
        hit_rate = (
            hits / (hits + misses)
            if hits is not None and misses is not None and hits + misses
            else None
        )
        return RedisMetrics(
            connected=True,
            status="connected",
            keyspace_hits=hits,
            keyspace_misses=misses,
            hit_rate=hit_rate,
            used_memory_bytes=memory.get("used_memory"),
            maxmemory_bytes=memory.get("maxmemory"),
            evicted_keys=stats.get("evicted_keys"),
            connected_clients=clients.get("connected_clients"),
            uptime_seconds=server.get("uptime_in_seconds"),
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    @property
    def configured(self) -> bool:
        return self._client is not None

    def set_revision_listener_ready(self, ready: bool) -> None:
        if ready and not self._revision_listener_ready:
            # A disconnected listener may have missed invalidations.
            self._pause_public_cache()
        self._revision_listener_ready = ready

    def _pause_public_cache(self) -> None:
        self._public_cache_resume_at = monotonic() + REVISION_TTL

    def _can_read_public_cache(self) -> bool:
        return (
            self.configured
            and self._revision_listener_ready
            and (monotonic() >= self._public_cache_resume_at)
        )

    def _revision_key(self, scope: str) -> str:
        return f"{self._prefix}rev:{scope}"

    async def invalidate_public_revisions(self, scopes: set[str]) -> None:
        keys = [self._revision_key(scope) for scope in scopes]
        if await self._run(lambda client: client.delete(*keys)) is None:
            self._pause_public_cache()

    def _projection_key(self, scope: str, revision: str, variant: str) -> str:
        digest = sha256(f"{revision}\0{variant}".encode()).hexdigest()
        return f"{self._prefix}cache:v2:{scope}:{digest}"

    async def _public_revision(
        self, sessions: async_sessionmaker[AsyncSession], scope: str
    ) -> str | None:
        key = self._revision_key(scope)

        async def lookup(client):
            return (await client.get(key),)

        result = await self._run(lookup)
        if result is None:
            return None
        if (current := result[0]) and not current.startswith(b"!"):
            return current.decode()

        async with self._revision_locks[hash(scope) % len(self._revision_locks)]:
            if not self._can_read_public_cache():
                return None
            current = await self._run(
                lambda client: client.eval(_CLAIM_REVISION, 1, key, f"!{uuid4().hex}", REVISION_TTL)
            )
            if current is None or not current.startswith(b"!"):
                return current.decode() if current else None
            async with sessions() as db:
                revision = await cache_revision(db, scope)
            if not self._can_read_public_cache():
                return None
            # DEL also removes the fill token, so a pre-commit query cannot republish it.
            stored = await self._run(
                lambda client: client.eval(_FILL_REVISION, 1, key, current, revision)
            )
            return revision if stored else None

    async def public_value[T: BaseModel](
        self,
        sessions: async_sessionmaker[AsyncSession],
        scope: str,
        model: type[T],
        load: Callable[[AsyncSession], Awaitable[T | PublicProjection[T]]],
        *,
        ttl: int,
        variant: str = "",
    ) -> T:
        """Resolve shared values before opening a database session."""

        def projection(value: T | PublicProjection[T]) -> PublicProjection[T]:
            return value if isinstance(value, PublicProjection) else PublicProjection(value)

        def decode(payload: bytes | None) -> T | None:
            if payload is None:
                return None
            deadline, separator, value = payload.partition(b"\n")
            try:
                if separator and (not deadline or datetime.now(UTC).timestamp() < float(deadline)):
                    return model.model_validate_json(value)
            except ValueError:
                return None
            return None

        def encode(projection: PublicProjection[T]) -> tuple[bytes, int]:
            remaining = ttl + randint(0, min(15, ttl // 5))
            deadline = b""
            if projection.valid_until is not None:
                # Enforce phase boundaries on the API clock even when Redis's clock differs.
                until = projection.valid_until.timestamp()
                deadline = str(until).encode()
                remaining = min(remaining, until - datetime.now(UTC).timestamp())
            return deadline + b"\n" + projection.value.model_dump_json().encode(), int(
                remaining * 1000
            )

        async def fallback() -> T:
            async with sessions() as db:
                revision = await cache_revision(db, scope)
                key = self._projection_key(scope, revision, variant)
                if (entry := self._cache.get(key)) is not None and entry[0] > monotonic():
                    self._cache.move_to_end(key)
                    if (value := decode(entry[1])) is not None:
                        return value
                result = projection(await load(db))
            payload, remaining = encode(result)
            if len(payload) <= 1024 * 1024 and remaining > 0:
                self._cache[key] = (monotonic() + remaining / 1000, payload)
                self._cache.move_to_end(key)
                if len(self._cache) > 64:
                    self._cache.popitem(last=False)
            return result.value

        async def read_or_load(revision: str) -> T | None:
            key = self._projection_key(scope, revision, variant)
            revision_key = self._revision_key(scope)
            expected = revision.encode()

            async def lookup() -> tuple[bool, T | None]:
                result = await self._run(lambda client: client.mget(revision_key, key))
                if self._can_read_public_cache() and result is not None and result[0] == expected:
                    return True, decode(result[1])
                return False, None

            current, value = await lookup()
            if not current or value is not None:
                return value
            async with self._projection_locks[hash(key) % len(self._projection_locks)]:
                current, value = await lookup()
                if not current or value is not None:
                    return value
                async with sessions() as db:
                    source_revision = await cache_revision(db, scope)
                    result = projection(await load(db))
                # Never publish a projection loaded after its revision was superseded.
                if source_revision == revision:
                    payload, remaining = encode(result)
                    if len(payload) <= 1024 * 1024 and remaining > 0:
                        await self._run(lambda client: client.set(key, payload, px=remaining))
                return result.value

        # Retry once when invalidation falls between the revision and projection reads.
        for _ in range(2):
            if not self._can_read_public_cache():
                break
            if (revision := await self._public_revision(sessions, scope)) is None:
                break
            if (value := await read_or_load(revision)) is not None:
                return value
        return await fallback()

    async def _shared_budget(self, db: AsyncSession, key: str, limit: int, seconds: int) -> int:
        # Serialize just this bucket. Read the clock after lock acquisition.
        bucket = sha256(key.encode()).digest()
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": int.from_bytes(bucket[:8], signed=True)},
        )
        delay = await db.scalar(
            text("""
                SELECT CASE WHEN count(*) >= :cap THEN
                    ceil(extract(epoch FROM min(expires_at) - statement_timestamp()))::int
                    ELSE 0 END
                FROM request_rate_hits WHERE bucket = :bucket AND expires_at > statement_timestamp()
            """),
            {"bucket": bucket, "cap": limit},
        )
        if delay:
            return delay
        await db.execute(
            text("""
                INSERT INTO request_rate_hits VALUES
                    (:bucket, statement_timestamp() + make_interval(secs => :seconds))
            """),
            {"bucket": bucket, "seconds": seconds},
        )
        # Bounded cleanup, including one-off subjects.
        if randint(1, 32) == 1:
            await db.execute(
                text("""
                DELETE FROM request_rate_hits WHERE ctid IN (
                    SELECT ctid FROM request_rate_hits WHERE expires_at <= statement_timestamp()
                    ORDER BY expires_at LIMIT 128
                )
            """)
            )
        return 0

    async def retry_after(self, scope: str, subject: str, *, limit: int, seconds: int) -> int:
        """Return a retry delay in seconds, or zero for an admitted request."""
        subject_key = sha256(subject.encode()).hexdigest()
        key = f"{self._prefix}rate:{scope}:{subject_key}"
        # Database-backed API instances always spend the same durable budget.
        # Never switch ledgers on Redis failure or recovery.
        if self.budget_sessions is not None:
            async with self.budget_sessions.begin() as db:
                return await self._shared_budget(db, key, limit, seconds)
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
