"""Public projection revisions and delivery of committed changes."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

import asyncpg
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.engine import URL

CHANNEL = "kf_public_cache_changed"
REVISION_TTL = 8
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PublicProjection[T: BaseModel]:
    value: T
    valid_until: datetime | None = None


async def cache_revision(db, scope: str) -> str:
    return (
        await db.scalar(
            text("SELECT revision::text FROM public.public_cache_revisions WHERE scope = :scope"),
            {"scope": scope},
        )
        or "0"
    )


def standings_scope(contest_key: str) -> str:
    return f"contest:{contest_key}:standings"


class CacheRevisionListener:
    """A dedicated LISTEN connection, independent of the API's session pool."""

    def __init__(
        self,
        url: URL,
        invalidate: Callable[[set[str]], Awaitable[None]],
        set_ready: Callable[[bool], None],
    ):
        self._dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
        self._invalidate = invalidate
        self._set_ready = set_ready
        self._connection: asyncpg.Connection | None = None
        self._markers: dict[str, asyncio.Event] = {}
        self._send_lock = asyncio.Lock()
        self._started = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        self._set_ready(False)
        self._task = asyncio.create_task(self._run())
        await self._started.wait()

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def synchronize(self) -> None:
        """Wait for earlier commit notifications before acknowledging an API write."""
        marker = f"!{uuid4().hex}"
        done = self._markers[marker] = asyncio.Event()
        try:
            async with asyncio.timeout(3):
                async with self._send_lock:
                    if self._connection is None:
                        return
                    await self._connection.execute("SELECT pg_notify($1, $2)", CHANNEL, marker)
                await done.wait()
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
            # Stop serving cached revisions until the listener has caught up.
            self._set_ready(False)
            if self._connection is not None:
                self._connection.terminate()
        finally:
            self._markers.pop(marker, None)

    async def _run(self) -> None:
        while True:
            connection = None
            changed: asyncio.Queue[str | None] = asyncio.Queue()
            try:
                connection = await asyncpg.connect(self._dsn, timeout=5, command_timeout=3)
                connection.add_termination_listener(lambda _, queue=changed: queue.put_nowait(None))
                await connection.add_listener(
                    CHANNEL,
                    lambda _conn, _pid, _channel, payload, queue=changed: queue.put_nowait(payload),
                )
                self._connection = connection
                self._set_ready(True)
                self._started.set()
                await self._consume(changed)
            except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
                logger.warning("Public cache revision listener disconnected")
            finally:
                self._set_ready(False)
                self._connection = None
                if connection is not None:
                    connection.terminate()
                for done in self._markers.values():
                    done.set()
                self._started.set()
            await asyncio.sleep(1)

    async def _consume(self, changed: asyncio.Queue[str | None]) -> None:
        while (item := await changed.get()) is not None:
            scopes = set()
            markers = []
            while True:
                if item.startswith("!"):
                    markers.append(item)
                else:
                    scopes.add(item)
                if changed.empty():
                    break
                item = changed.get_nowait()
                if item is None:
                    return
            if scopes:
                await self._invalidate(scopes)
            for marker in markers:
                if (done := self._markers.get(marker)) is not None:
                    done.set()
