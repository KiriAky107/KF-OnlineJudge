"""Bounded local IPC for a clangd service outside the web container."""

import argparse
import asyncio
import json
import os
import re
import socket
from dataclasses import asdict, dataclass
from pathlib import Path

from .clangd_completion import (
    ClangdCompletion,
    CompletionLanguage,
    CompletionUnavailable,
    SemanticCandidate,
)
from .editor_analysis import EXTRA_LANGUAGES, EditorAnalysis

_LIMIT = 800 * 1024
_SCOPE = re.compile(r"[0-9a-f-]{36}/[0-9a-f-]{36}")


def _frame(data) -> bytes:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    if len(raw) > _LIMIT:
        raise ValueError("completion message too large")
    return raw


async def _read(reader):
    return json.loads(await reader.readuntil(b"\n"))


@dataclass(frozen=True, slots=True)
class SocketClangdCompletion:
    path: Path

    async def _request(self, message):
        writer = None
        try:
            async with asyncio.timeout(8):
                reader, writer = await asyncio.open_unix_connection(self.path, limit=_LIMIT)
                writer.write(_frame(message))
                await writer.drain()
                return await _read(reader)
        except TimeoutError:
            raise CompletionUnavailable("analysis_timeout") from None
        except (OSError, EOFError):
            raise CompletionUnavailable("service_unavailable") from None
        except (ValueError, asyncio.LimitOverrunError):
            raise CompletionUnavailable("invalid_analysis_response") from None
        finally:
            if writer is not None:
                writer.close()

    async def available(self) -> bool:
        try:
            return await self._request({"kind": "probe"}) is True
        except CompletionUnavailable:
            return False

    async def prepare(self, language: CompletionLanguage, source: str, scope: str) -> None:
        await self._request(dict(kind="prepare", language=language, source=source, scope=scope))

    async def complete(
        self,
        language: CompletionLanguage,
        source: str,
        line: int,
        character: int,
        scope: str | None = None,
    ) -> tuple[SemanticCandidate, ...]:
        message = dict(
            kind="complete", language=language, source=source, line=line, character=character
        )
        if scope is not None:
            message["scope"] = scope
        result = await self._request(message)
        if isinstance(result, dict) and isinstance(result.get("error"), str):
            raise CompletionUnavailable(result["error"])
        if result is None:
            raise CompletionUnavailable("service_unavailable")
        if not isinstance(result, list) or len(result) > 40:
            raise CompletionUnavailable("invalid_analysis_response")
        try:
            items = tuple(SemanticCandidate(**item) for item in result)
        except TypeError:
            raise CompletionUnavailable("invalid_analysis_response") from None
        if any(not isinstance(item.name, str) or not isinstance(item.kind, str) for item in items):
            raise CompletionUnavailable("invalid_analysis_response")
        return items


async def serve(
    listener: socket.socket, completion: ClangdCompletion, analysis: EditorAnalysis | None = None
) -> None:
    if not await completion.available():
        raise SystemExit("isolated clangd probe failed")
    if analysis is not None:
        analysis.start()
    slot = asyncio.Semaphore(1)

    async def handle(reader, writer):
        result = None
        try:
            async with asyncio.timeout(1):
                message = await _read(reader)
            if message == {"kind": "probe"}:
                result = True
            elif isinstance(message, dict):
                kind, language, source = (
                    message.get(name) for name in ("kind", "language", "source")
                )
                scope = message.get("scope")
                scoped = isinstance(scope, str) and _SCOPE.fullmatch(scope) is not None
                if language in ("c17", "cpp20", *EXTRA_LANGUAGES) and isinstance(source, str):
                    if slot.locked():
                        raise CompletionUnavailable("analysis_busy")
                    async with slot:
                        if kind == "prepare" and scoped and language in ("c17", "cpp20"):
                            await completion.prepare(language, source, scope)
                            result = True
                        elif kind == "complete" and (scoped or "scope" not in message):
                            line, character = message.get("line"), message.get("character")
                            if type(line) is int and type(character) is int:
                                if language in ("c17", "cpp20"):
                                    items = await completion.complete(
                                        language, source, line, character, scope
                                    )
                                elif analysis is not None:
                                    items = await analysis.complete(
                                        language, source, line, character
                                    )
                                else:
                                    raise CompletionUnavailable("language_unavailable")
                                result = [asdict(item) for item in items]
        except CompletionUnavailable as error:
            result = {"error": error.reason}
        except (
            OSError,
            EOFError,
            TimeoutError,
            ValueError,
            asyncio.LimitOverrunError,
        ):
            pass
        try:
            async with asyncio.timeout(1):
                writer.write(_frame(result))
                await writer.drain()
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()

    try:
        async with await asyncio.start_unix_server(handle, sock=listener, limit=_LIMIT) as server:
            await server.serve_forever()
    finally:
        await completion.close()
        if analysis is not None:
            await analysis.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--toolchain-usr", type=Path)
    parser.add_argument("--analyzers", type=Path)
    parser.add_argument("--python-runtime", type=Path)
    parser.add_argument("--java-runtime", type=Path)
    options = parser.parse_args()
    if options.runtime_root is not None:
        if any(
            (options.toolchain_usr, options.analyzers, options.python_runtime, options.java_runtime)
        ):
            parser.error("--runtime-root cannot be combined with individual runtime paths")
        options.toolchain_usr = options.runtime_root / "usr"
        options.analyzers = options.runtime_root / "analyzers"
        for option, name in (("python_runtime", "python"), ("java_runtime", "java")):
            runtime = options.runtime_root / name
            if runtime.is_dir():
                setattr(options, option, runtime)
    if options.toolchain_usr is None:
        parser.error("provide --runtime-root or --toolchain-usr")
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise SystemExit("requires one systemd listening socket")
    with socket.socket(fileno=3) as listener:
        if listener.family != socket.AF_UNIX or not listener.getsockopt(
            socket.SOL_SOCKET, socket.SO_ACCEPTCONN
        ):
            raise SystemExit("expected a listening Unix socket")
        completion = ClangdCompletion(options.toolchain_usr)
        analysis = None
        if options.analyzers is not None:
            analysis = EditorAnalysis(
                completion, options.python_runtime, options.java_runtime, options.analyzers
            )
        asyncio.run(serve(listener, completion, analysis))


if __name__ == "__main__":
    main()
