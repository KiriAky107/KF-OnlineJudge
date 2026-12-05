"""Bounded MCP discovery against one validated HTTPS origin."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import monotonic

import httpx
from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS
from mcp.types import LATEST_PROTOCOL_VERSION
from pydantic import SecretStr, ValidationError

from kf_oj.contracts.agent_settings import DiscoveredMcpTool, McpConnection, McpProbe
from kf_oj.infra.model_endpoint import ModelEndpointBlocked, model_destination, validate_endpoint

_MAX_RESPONSE_BYTES = 256 * 1024
_MAX_PAGES = 5
_MAX_TOOLS = 100


class DiscoveryRejected(ValueError):
    pass


async def _chunks(response: httpx.Response) -> AsyncIterator[bytes]:
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ValueError("unsupported response encoding")
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > _MAX_RESPONSE_BYTES:
            raise ValueError("MCP response too large")
        yield chunk


async def _events(response: httpx.Response) -> AsyncIterator[tuple[bytes, bytes]]:
    if _media(response) != "text/event-stream":
        raise ValueError("expected MCP event stream")
    pending = b""
    data: list[bytes] = []
    event = b"message"
    async for chunk in _chunks(response):
        lines = (pending + chunk).split(b"\n")
        pending = lines.pop()
        for line in lines:
            line = line.removesuffix(b"\r")
            if not line:
                if data:
                    yield event, b"\n".join(data)
                data.clear()
                event = b"message"
                continue
            key, _, value = line.partition(b":")
            if key == b"event":
                event = value.removeprefix(b" ")
            elif key == b"data":
                data.append(value.removeprefix(b" "))


def _media(response: httpx.Response) -> str:
    return response.headers.get("content-type", "").partition(";")[0].strip().lower()


def _rpc_result(message: object, request_id: int) -> dict | None:
    if (
        not isinstance(message, dict)
        or message.get("jsonrpc") != "2.0"
        or type(message.get("id")) is not int
        or message["id"] != request_id
        or "method" in message
    ):
        return None
    if "error" in message:
        raise DiscoveryRejected
    if not isinstance(message.get("result"), dict):
        raise ValueError("invalid MCP result")
    return message["result"]


async def _event_result(events: AsyncIterator[tuple[bytes, bytes]], request_id: int) -> dict:
    async for event, data in events:
        if (
            event == b"message"
            and (result := _rpc_result(json.loads(data), request_id)) is not None
        ):
            return result
    raise ValueError("missing MCP result")


class _Discovery:
    def __init__(self, client: httpx.AsyncClient, config: McpConnection, token: str) -> None:
        self._client = client
        self._origin = httpx.URL(config.endpoint)
        self._token = token
        self._request_id = 0
        self._headers = {"Accept-Encoding": "identity"}

    async def connect(self) -> None:
        url, headers, self._extensions = await model_destination(
            str(self._origin), None, allow_fake_ip=False
        )
        self._url = httpx.URL(url)
        self._headers.update(headers)
        if self._token:
            self._headers["Authorization"] = f"Bearer {self._token}"

    @asynccontextmanager
    async def _request(self, method: str, url: httpx.URL, accept: str, **kwargs):
        async with self._client.stream(
            method,
            url,
            headers={**self._headers, "Accept": accept},
            extensions=self._extensions,
            **kwargs,
        ) as response:
            response.raise_for_status()
            yield response

    async def _rpc(
        self,
        url: httpx.URL,
        method: str,
        params: dict,
        *,
        events: AsyncIterator[tuple[bytes, bytes]] | None = None,
    ) -> dict:
        request = {"jsonrpc": "2.0", "method": method, "params": params}
        notification = method == "notifications/initialized"
        if not notification:
            self._request_id += 1
            request["id"] = self._request_id
        async with self._request(
            "POST", url, "application/json, text/event-stream", json=request
        ) as response:
            if method == "initialize" and events is None:
                session_id = response.headers.get("mcp-session-id")
                if session_id is not None:
                    if not 1 <= len(session_id) <= 1024 or any(
                        not 33 <= ord(char) <= 126 for char in session_id
                    ):
                        raise ValueError("invalid MCP session ID")
                    self._headers["MCP-Session-Id"] = session_id
            if notification:
                return {}
            if events is None:
                if _media(response) == "text/event-stream":
                    return await _event_result(_events(response), self._request_id)
                if _media(response) == "application/json":
                    body = b"".join([chunk async for chunk in _chunks(response)])
                    result = _rpc_result(json.loads(body), self._request_id)
                    if result is not None:
                        return result
                raise ValueError("missing MCP result")
        return await _event_result(events, self._request_id)

    async def _list(
        self, url: httpx.URL, events: AsyncIterator[tuple[bytes, bytes]] | None = None
    ) -> tuple[list[DiscoveredMcpTool], bool]:
        result = await self._rpc(
            url,
            "initialize",
            {
                "protocolVersion": LATEST_PROTOCOL_VERSION if events is None else "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "kf-oj", "version": "1"},
            },
            events=events,
        )
        version = result.get("protocolVersion")
        if version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise ValueError("unsupported MCP protocol")
        self._headers["MCP-Protocol-Version"] = version
        await self._rpc(url, "notifications/initialized", {}, events=events)
        discovered: dict[str, DiscoveredMcpTool] = {}
        cursor = None
        for _ in range(_MAX_PAGES):
            page = await self._rpc(
                url, "tools/list", {"cursor": cursor} if cursor else {}, events=events
            )
            if not isinstance(page.get("tools"), list):
                raise ValueError("invalid MCP tool list")
            for entry in page["tools"]:
                tool = self._summarize(entry)
                if tool is None:
                    continue
                if len(discovered) == _MAX_TOOLS and tool.name not in discovered:
                    return list(discovered.values()), True
                discovered[tool.name] = tool
            cursor = page.get("nextCursor")
            if cursor is None:
                return list(discovered.values()), False
            if not isinstance(cursor, str) or not 1 <= len(cursor) <= 1024:
                raise ValueError("invalid MCP cursor")
        return list(discovered.values()), True

    def _summarize(self, entry: object) -> DiscoveredMcpTool | None:
        if not isinstance(entry, dict):
            return None
        name, description = entry.get("name"), entry.get("description")
        if not isinstance(name, str) or (self._token and self._token in name):
            return None
        annotations = entry.get("annotations")
        read_only = (
            isinstance(annotations, dict)
            and annotations.get("readOnlyHint") is True
            and annotations.get("destructiveHint") is not True
        )
        description = description if isinstance(description, str) else ""
        if self._token:
            description = description.replace(self._token, "••••••••")
        try:
            return DiscoveredMcpTool(name=name, description=description[:512], read_only=read_only)
        except ValidationError:
            return None

    async def _sse_endpoint(self, events: AsyncIterator[tuple[bytes, bytes]]) -> httpx.URL:
        async for event, data in events:
            if event != b"endpoint":
                continue
            endpoint = data.decode("utf-8")
            if not 1 <= len(endpoint) <= 2048 or "#" in endpoint or "\\" in endpoint:
                raise ModelEndpointBlocked
            destination = self._origin.join(endpoint)
            validate_endpoint(str(destination.copy_with(query=None)), None, allow_fake_ip=False)
            if (destination.scheme, destination.host, destination.port) != (
                self._origin.scheme,
                self._origin.host,
                self._origin.port,
            ):
                raise ModelEndpointBlocked
            if self._token and self._token in str(destination):
                raise ModelEndpointBlocked
            # SSE advertises a session-specific POST path on the validated origin.
            return self._url.copy_with(raw_path=destination.raw_path)
        raise ValueError("missing MCP SSE endpoint")

    async def list_tools(self, transport: str) -> tuple[list[DiscoveredMcpTool], bool]:
        if transport == "streamable_http":
            try:
                return await self._list(self._url)
            finally:
                if "MCP-Session-Id" in self._headers:
                    try:
                        async with asyncio.timeout(1):
                            async with self._request("DELETE", self._url, "application/json"):
                                pass
                    except (TimeoutError, httpx.HTTPError):
                        pass
        async with self._request("GET", self._url, "text/event-stream") as response:
            events = _events(response)
            return await self._list(await self._sse_endpoint(events), events)


async def probe_mcp(config: McpConnection, credential: SecretStr | None) -> McpProbe:
    start = monotonic()
    status = "connected"
    tools = []
    truncated = False
    try:
        async with (
            asyncio.timeout(config.timeout_seconds),
            httpx.AsyncClient(
                follow_redirects=False, trust_env=False, timeout=config.timeout_seconds
            ) as client,
        ):
            validate_endpoint(config.endpoint, None, allow_fake_ip=False)
            discovery = _Discovery(
                client, config, credential.get_secret_value() if credential else ""
            )
            await discovery.connect()
            tools, truncated = await discovery.list_tools(config.transport)
    except ModelEndpointBlocked:
        status = "blocked"
    except (TimeoutError, httpx.TimeoutException):
        status = "timeout"
    except (DiscoveryRejected, httpx.HTTPStatusError):
        status = "rejected"
    except (OSError, httpx.HTTPError):
        status = "unreachable"
    except (ValueError, RecursionError, httpx.InvalidURL):
        status = "invalid_response"
    return McpProbe(
        status=status,
        elapsed_ms=round((monotonic() - start) * 1000),
        tools=tools,
        truncated=truncated,
    )
