"""Run the optional Python and Java analyzers in disposable, offline processes."""

import asyncio
import re
from dataclasses import dataclass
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


@dataclass(frozen=True)
class EditorAnalysis:
    clangd: ClangdCompletion
    python_runtime: Path | None
    java_runtime: Path | None
    analyzers: Path

    async def complete(self, language: str, source: str, line: int, character: int):
        offset = completion_offset(source, line, character)
        if language == "python313" and self.python_runtime is not None:
            runtime = self.python_runtime
            options = ("/runtime/bin/python3", "-B", "/analyzers/python_completion.py")
            line_start = source.rfind("\n", 0, offset) + 1
            position = f"{line + 1} {offset - line_start}"
        elif language == "java21" and self.java_runtime is not None:
            runtime = self.java_runtime
            options = (
                "/runtime/bin/java",
                "-Xms16m",
                "-Xmx128m",
                "-XX:+UseSerialGC",
                "-XX:ActiveProcessorCount=1",
                "-XX:CompressedClassSpaceSize=32m",
                "-XX:MaxMetaspaceSize=96m",
                "-XX:ReservedCodeCacheSize=32m",
                "-XX:-UsePerfData",
                "-cp",
                "/analyzers/java",
                "JavaCompletion",
            )
            position = str(len(source[:offset].encode("utf-16-le")) // 2)
        else:
            raise CompletionUnavailable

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
        except (OSError, TimeoutError):
            raise CompletionUnavailable from None
        finally:
            if process is not None and process.returncode is None:
                await _stop(process)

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
