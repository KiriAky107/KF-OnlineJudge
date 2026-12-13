"""Bound request bytes and upload time before schema parsing can allocate large inputs."""

import asyncio
import re

from starlette.responses import JSONResponse

from kf_oj.contracts.community import DISCUSSION_IMAGE_BYTE_LIMIT
from kf_oj.contracts.identity import AVATAR_BYTE_LIMIT
from kf_oj.contracts.site import CAROUSEL_IMAGE_BYTE_LIMIT, SITE_IMAGE_BYTE_LIMIT


class BodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            await self.app(scope, receive, send)
            return
        if scope["method"] == "POST" and scope["path"] in {
            "/api/v1/admin/problem-exchange/preview",
            "/api/v1/admin/problem-exchange/confirm",
        }:
            # These handlers enforce a deadline and byte/chunk caps after administrator checks.
            await self.app(scope, receive, send)
            return
        if scope["method"] == "PUT" and re.fullmatch(
            r"/api/v1/admin/problem-imports/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/archive",
            scope["path"],
        ):
            # Only this exact endpoint can stream. Its live administrator gate runs
            # before receive(), then its service enforces actual bytes/chunks/deadline.
            await self.app(scope, receive, send)
            return
        limit = (
            8192
            if scope["path"]
            in {"/api/v1/auth/login", "/api/v1/auth/register", "/api/v1/auth/register/code"}
            else 1024 * 1024
        )
        if scope["path"].startswith("/api/v1/learning/agent/"):
            limit = 32 * 1024
        if scope["path"] == "/api/v1/auth/me/avatar":
            limit = AVATAR_BYTE_LIMIT
        if scope["method"] == "PUT" and scope["path"] in {
            "/api/v1/admin/settings/site/logo",
            "/api/v1/admin/settings/site/favicon",
        }:
            limit = SITE_IMAGE_BYTE_LIMIT
        if scope["method"] == "POST" and scope["path"] == "/api/v1/admin/carousel/images":
            limit = CAROUSEL_IMAGE_BYTE_LIMIT
        if scope["method"] == "POST" and scope["path"] in {
            "/api/v1/discussions/images",
            "/api/v1/admin/statement-images",
        }:
            limit = DISCUSSION_IMAGE_BYTE_LIMIT
        if scope["path"] == "/api/v1/submissions":
            # Max256KiB UTF-8 source, worst-case JSON escaping plus bounded metadata.
            limit = 6 * 256 * 1024 + 8192
        if scope["path"] == "/api/v1/self-tests":
            limit = 6 * (256 + 64) * 1024 + 8192
        if scope["method"] == "POST" and (
            scope["path"] in {"/api/v1/admin/problems", "/api/v1/admin/problem-test-files/prepare"}
            or re.fullmatch(r"/api/v1/admin/problems/[0-9a-fA-F-]{36}/revisions", scope["path"])
        ):
            # Bound encoded test data, escaped Markdown and up to ten public samples.
            limit = 16 * 1024**2
        headers = dict(scope.get("headers", []))
        length = headers.get(b"content-length")
        if length is not None:
            try:
                size = int(length)
                if size < 0 or size > limit:
                    raise ValueError
            except ValueError:
                await JSONResponse({"detail": "request body outside byte policy"}, 413)(
                    scope, receive, send
                )
                return
        # Buffer a finite body so errors can be returned before response headers are sent.
        chunks, size, received_chunks = [], 0, 0
        try:
            async with asyncio.timeout(10):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    body = message.get("body", b"")
                    size += len(body)
                    received_chunks += 1
                    if size > limit or received_chunks > 1024:
                        await JSONResponse({"detail": "request body outside byte policy"}, 413)(
                            scope, receive, send
                        )
                        return
                    chunks.append(body)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await JSONResponse({"detail": "request body deadline exceeded"}, 408)(
                scope, receive, send
            )
            return
        body = b"".join(chunks)
        delivered = False

        async def bounded_receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, bounded_receive, send)
