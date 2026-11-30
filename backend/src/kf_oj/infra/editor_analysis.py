"""Run the optional Python and Java analyzers in disposable, offline processes."""

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path

from .clangd_completion import (
    ClangdCompletion,
    CompletionUnavailable,
    SemanticCandidate,
    _stop,
    completion_offset,
)

EXTRA_LANGUAGES = ("python313", "java21")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,127}")
_KINDS = {"method", "function", "field", "variable", "type", "enum"}
_OUTPUT_LIMIT = 8192


@dataclass
class EditorAnalysis:
    clangd: ClangdCompletion
    python_runtime: Path | None
    java_runtime: Path | None
    analyzers: Path
    _prepared: dict[str, asyncio.Task[asyncio.subprocess.Process | str]] = field(
        default_factory=dict, init=False
    )
    _closing: bool = field(default=False, init=False)

    def start(self) -> None:
        for language in EXTRA_LANGUAGES:
            if self._runtime(language) is not None and language not in self._prepared:
                self._reserve(language)

    def _reserve(self, language: str) -> None:
        if not self._closing:
            self._prepared[language] = asyncio.create_task(self._prepare(language))

    async def close(self) -> None:
        self._closing = True
        tasks = tuple(self._prepared.values())
        self._prepared.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        for process in await asyncio.gather(*tasks, return_exceptions=True):
            if isinstance(process, asyncio.subprocess.Process):
                await _stop(process)

    def _runtime(self, language: str) -> Path | None:
        return {"python313": self.python_runtime, "java21": self.java_runtime}.get(language)

    async def _prepare(self, language: str) -> asyncio.subprocess.Process | str:
        runtime = self._runtime(language)
        assert runtime is not None
        if language == "python313":
            options = ("/runtime/bin/python3", "-B", "/analyzers/python_completion.py")
        else:
            options = (
                "/runtime/bin/java",
                "-Xms16m",
                "-Xmx128m",
                "-XX:+UseSerialGC",
                "-XX:TieredStopAtLevel=1",
                "-XX:ActiveProcessorCount=1",
                "-XX:CompressedClassSpaceSize=32m",
                "-XX:MaxMetaspaceSize=96m",
                "-XX:ReservedCodeCacheSize=32m",
                "-XX:-UsePerfData",
                "-cp",
                "/analyzers/java",
                "JavaCompletion",
            )
        process = None
        try:
            async with asyncio.timeout(7):
                process = await asyncio.create_subprocess_exec(
                    *self._command(runtime),
                    *options,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    env={},
                )
                assert process.stdout is not None
                if await process.stdout.readexactly(6) != b"ready\n":
                    raise CompletionUnavailable
                return process
        except (OSError, TimeoutError, EOFError, CompletionUnavailable) as error:
            reason = "analysis_timeout" if isinstance(error, TimeoutError) else "analysis_failed"
            if process is not None:
                await _stop(process)
            return reason
        except asyncio.CancelledError:
            if process is not None:
                await _stop(process)
            raise

    async def complete(self, language: str, source: str, line: int, character: int):
        offset = completion_offset(source, line, character)
        if self._runtime(language) is None:
            raise CompletionUnavailable("language_unavailable")
        if language == "python313":
            line_start = source.rfind("\n", 0, offset) + 1
            position = f"{line + 1} {offset - line_start}"
        else:
            position = str(len(source[:offset].encode("utf-16-le")) // 2)

        prepared = self._prepared.pop(language, None)
        process = None
        try:
            async with asyncio.timeout(7):
                candidate = (
                    await prepared if prepared is not None else await self._prepare(language)
                )
                if prepared is not None and (
                    isinstance(candidate, str) or candidate.returncode is not None
                ):
                    candidate = await self._prepare(language)
                if isinstance(candidate, str):
                    raise CompletionUnavailable(candidate)
                process = candidate
                assert process.stdin is not None and process.stdout is not None
                process.stdin.write(f"{position}\n".encode() + source.encode())
                await process.stdin.drain()
                process.stdin.close()
                try:
                    await process.stdout.readexactly(_OUTPUT_LIMIT)
                except asyncio.IncompleteReadError as result:
                    output = result.partial
                else:
                    raise CompletionUnavailable
                if await process.wait() != 0:
                    raise CompletionUnavailable
        except TimeoutError:
            raise CompletionUnavailable("analysis_timeout") from None
        except OSError:
            raise CompletionUnavailable from None
        finally:
            if process is not None and process.returncode is None:
                await _stop(process)
            self._reserve(language)

        candidates: dict[str, SemanticCandidate] = {}
        for row in output.decode("utf-8", errors="replace").splitlines():
            name, _, kind = row.partition("\t")
            if _IDENTIFIER.fullmatch(name) and kind in _KINDS:
                candidates.setdefault(name, SemanticCandidate(name, kind))
                if len(candidates) == 40:
                    break
        return tuple(candidates.values())

    def _command(self, runtime: Path) -> tuple[str, ...]:
        usr = self.clangd.toolchain_usr
        lib64 = "usr/lib64" if (usr / "lib64").is_dir() else "usr/lib"
        return (
            str(self.clangd.resource_limiter),
            "--as=2147483648:2147483648",
            "--cpu=6:6",
            "--fsize=8388608:8388608",
            "--nofile=64:64",
            "--core=0:0",
            "--",
            str(self.clangd.bubblewrap),
            "--unshare-all",
            "--unshare-user",
            "--disable-userns",
            "--die-with-parent",
            "--new-session",
            "--clearenv",
            "--setenv",
            "HOME",
            "/work",
            "--ro-bind",
            str(usr),
            "/usr",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            lib64,
            "/lib64",
            "--ro-bind",
            str(runtime),
            "/runtime",
            "--ro-bind",
            str(self.analyzers),
            "/analyzers",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--dir",
            "/work",
            "--chdir",
            "/work",
            "--remount-ro",
            "/",
            "--",
        )
