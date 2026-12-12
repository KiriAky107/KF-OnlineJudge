"""Private immutable byte store. Authorization is applied before calling this adapter."""

import fcntl
import hashlib
import os
import re
import stat
import struct
import time
from collections.abc import Iterator
from contextlib import contextmanager
from heapq import nsmallest
from pathlib import Path
from uuid import uuid4
from zlib import crc32

from kf_oj.contracts.judging import MAX_PACKAGE_BYTES, ArtifactReference

DIGEST = re.compile(r"[0-9a-f]{64}\Z")
TEMP = re.compile(r"\.tmp-[0-9a-f]{32}\Z")

# A disposable, checksummed cache in the existing lock file, shared by all writers.
# Directory change time, last full scan (seconds), files, bytes.
_USAGE = struct.Struct("!QQQQ")
_RECONCILE_SECONDS = 3600


class ArtifactError(ValueError):
    """Sanitized artifact failure; never includes paths or private byte content."""


class ArtifactStore:
    def __init__(self, root: Path, *, max_bytes: int = 512 * 1024 * 1024, max_files: int = 4096):
        if not 1 <= max_bytes <= 16 * 1024**3 or not 1 <= max_files <= 65536:
            raise ArtifactError("invalid storage capacity")
        root = root.absolute()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.resolve() != root:
            raise ArtifactError("storage root must not contain links")
        self._directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        self.max_bytes = max_bytes
        self.max_files = max_files
        info = os.fstat(self._directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            os.close(self._directory)
            raise ArtifactError("storage root must be private and owned")
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            os.close(self._directory)
            self._closed = True

    @contextmanager
    def exclusive(self) -> Iterator[int]:
        # Open a different description for every operation: flock also serializes threads.
        descriptor = os.open(
            ".lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=self._directory,
        )
        try:
            self._regular(os.fstat(descriptor))
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ArtifactError("storage lock deadline exceeded") from None
                    time.sleep(0.01)
            yield descriptor
        finally:
            os.close(descriptor)

    @staticmethod
    def _regular(info: os.stat_result) -> None:
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ArtifactError("invalid storage entry")

    def _entries(self) -> Iterator[tuple[str, os.stat_result]]:
        with os.scandir(self._directory) as directory:
            for entry in directory:
                if entry.name == ".lock":
                    continue
                if not DIGEST.fullmatch(entry.name) and not TEMP.fullmatch(entry.name):
                    raise ArtifactError("unexpected storage entry")
                info = entry.stat(follow_symlinks=False)
                self._regular(info)
                yield entry.name, info

    def _record(self, lock: int, scanned: int, files: int, size: int) -> None:
        data = _USAGE.pack(os.fstat(self._directory).st_ctime_ns, scanned, files, size)
        record = data + crc32(data).to_bytes(4)
        if os.pwrite(lock, record, 0) != len(record):
            raise ArtifactError("incomplete storage accounting")

    def _usage(self, lock: int) -> tuple[int, int, int]:
        # A missing/torn record, interrupted mutation or out-of-band directory
        # change requires a recount. In-place size drift is reconciled hourly.
        now = int(time.time())
        raw = os.pread(lock, _USAGE.size + 4, 0)
        data = raw[:-4]
        if len(data) == _USAGE.size and raw[-4:] == crc32(data).to_bytes(4):
            changed, scanned, files, size = _USAGE.unpack(data)
            if (
                changed == os.fstat(self._directory).st_ctime_ns
                and 0 <= now - scanned < _RECONCILE_SECONDS
            ):
                return scanned, files, size
        files = size = 0
        for _, info in self._entries():
            files += 1
            size += info.st_size
        self._record(lock, now, files, size)
        return now, files, size

    def usage(self) -> dict[str, int]:
        with self.exclusive() as lock:
            _, files, size = self._usage(lock)
            disk = os.fstatvfs(self._directory)
            used = disk.f_blocks - disk.f_bfree
            return {
                "files": files,
                "bytes": size,
                "max_files": self.max_files,
                "max_bytes": self.max_bytes,
                "disk_percent": 100 * used // max(1, used + disk.f_bavail),
            }

    @contextmanager
    def _publish(self, reference: ArtifactReference):
        """Yield a staging file, or None for a digest the caller must verify."""
        with self.exclusive() as lock:
            scanned, files, size = self._usage(lock)
            try:
                info = os.stat(reference.digest, dir_fd=self._directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                self._regular(info)
                yield None
                return
            if files >= self.max_files or size + reference.bytes > self.max_bytes:
                raise ArtifactError("storage capacity exhausted")
            # Invalidate before mutation even on filesystems with coarse timestamps.
            os.ftruncate(lock, 0)
            temporary = ".tmp-" + uuid4().hex
            descriptor = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=self._directory,
            )
            try:
                with os.fdopen(descriptor, "wb") as output:
                    yield output
                    output.flush()
                    os.fsync(output.fileno())
                os.rename(
                    temporary,
                    reference.digest,
                    src_dir_fd=self._directory,
                    dst_dir_fd=self._directory,
                )
                os.fsync(self._directory)
                self._record(lock, scanned, files + 1, size + reference.bytes)
            finally:
                try:
                    os.unlink(temporary, dir_fd=self._directory)
                except FileNotFoundError:
                    pass

    @staticmethod
    def reference(data: bytes) -> ArtifactReference:
        if type(data) is not bytes or len(data) > MAX_PACKAGE_BYTES:
            raise ArtifactError("artifact size outside policy")
        return ArtifactReference(digest=hashlib.sha256(data).hexdigest(), bytes=len(data))

    def put(self, data: bytes, expected: ArtifactReference | None = None) -> ArtifactReference:
        reference = self.reference(data)
        if expected is not None and reference != expected:
            raise ArtifactError("artifact digest or length mismatch")
        with self._publish(reference) as output:
            if output is None:
                self._read(reference)
            else:
                output.write(data)
        return reference

    def _read(self, reference: ArtifactReference) -> bytes:
        if (
            type(reference.digest) is not str
            or not DIGEST.fullmatch(reference.digest)
            or type(reference.bytes) is not int
            or not 0 <= reference.bytes <= MAX_PACKAGE_BYTES
        ):
            raise ArtifactError("invalid artifact reference")
        try:
            descriptor = os.open(
                reference.digest,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=self._directory,
            )
            with os.fdopen(descriptor, "rb") as source:
                info = os.fstat(source.fileno())
                self._regular(info)
                if info.st_size != reference.bytes:
                    raise ArtifactError("artifact digest or length mismatch")
                data = source.read(reference.bytes + 1)
                if self.reference(data) != reference:
                    raise ArtifactError("artifact digest or length mismatch")
                return data
        except OSError:
            raise ArtifactError("artifact unavailable") from None

    def read_snapshot(self, reference: ArtifactReference) -> bytes:
        """Read a verified immutable copy without creating a lock on a read-only mount."""
        return self._read(reference)

    def read(self, reference: ArtifactReference) -> bytes:
        with self.exclusive():
            return self._read(reference)

    def verify(self, reference: ArtifactReference) -> None:
        """Verify publication inputs with a 64 KiB buffer, without exposing hidden bytes."""
        self.verified_prefix(reference, 0)

    def verified_prefix(self, reference: ArtifactReference, maximum: int) -> bytes:
        """Return only the requested prefix after checking the full artifact."""
        ArtifactReference.model_validate(reference)
        if not 0 <= maximum <= 65536:
            raise ValueError("invalid artifact prefix bound")
        prefix = bytearray()
        with self.exclusive():
            try:
                descriptor = os.open(
                    reference.digest,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                    dir_fd=self._directory,
                )
                with os.fdopen(descriptor, "rb") as source:
                    before = os.fstat(source.fileno())
                    self._regular(before)
                    if before.st_size != reference.bytes:
                        raise ArtifactError("artifact digest or length mismatch")
                    digest = hashlib.sha256()
                    remaining = reference.bytes
                    while remaining:
                        data = source.read(min(65536, remaining))
                        if not data:
                            raise ArtifactError("artifact digest or length mismatch")
                        digest.update(data)
                        prefix.extend(data[: max(0, maximum - len(prefix))])
                        remaining -= len(data)
                    after = os.fstat(source.fileno())
                    if (
                        source.read(1)
                        or digest.hexdigest() != reference.digest
                        or any(
                            getattr(before, k) != getattr(after, k)
                            for k in (
                                "st_dev",
                                "st_ino",
                                "st_nlink",
                                "st_mode",
                                "st_uid",
                                "st_size",
                                "st_mtime_ns",
                                "st_ctime_ns",
                            )
                        )
                    ):
                        raise ArtifactError("artifact input changed")
            except OSError:
                raise ArtifactError("artifact unavailable") from None
        return bytes(prefix)

    def put_file(self, source: int, expected: ArtifactReference) -> ArtifactReference:
        """Adopt a validated private FD without buffering a hidden testcase in memory."""
        ArtifactReference(digest=expected.digest, bytes=expected.bytes)
        before = os.fstat(source)
        self._regular(before)
        if before.st_size != expected.bytes:
            raise ArtifactError("artifact digest or length mismatch")

        def unchanged(descriptor, original):
            current = os.fstat(descriptor)
            fields = (
                "st_dev",
                "st_ino",
                "st_nlink",
                "st_mode",
                "st_uid",
                "st_size",
                "st_mtime_ns",
                "st_ctime_ns",
            )
            if any(getattr(current, k) != getattr(original, k) for k in fields):
                raise ArtifactError("artifact input changed")

        def stream(descriptor, *, output=None):
            digest = hashlib.sha256()
            for offset in range(0, expected.bytes, 65536):
                data = os.pread(descriptor, min(65536, expected.bytes - offset), offset)
                if len(data) != min(65536, expected.bytes - offset):
                    raise ArtifactError("artifact digest or length mismatch")
                digest.update(data)
                if output is not None:
                    output.write(data)
            if digest.hexdigest() != expected.digest:
                raise ArtifactError("artifact digest or length mismatch")

        with self._publish(expected) as output:
            if output is None:
                existing = os.open(
                    expected.digest,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                    dir_fd=self._directory,
                )
                try:
                    self._regular(os.fstat(existing))
                    if os.fstat(existing).st_size != expected.bytes:
                        raise ArtifactError("artifact digest or length mismatch")
                    stream(source)
                    stream(existing)
                finally:
                    os.close(existing)
            else:
                stream(source, output=output)
                unchanged(source, before)
        unchanged(source, before)
        return expected

    def remove(self, digest: str) -> None:
        if not DIGEST.fullmatch(digest):
            raise ArtifactError("invalid artifact identifier")
        with self.exclusive() as lock:
            scanned, files, size = self._usage(lock)
            try:
                info = os.stat(digest, dir_fd=self._directory, follow_symlinks=False)
                self._regular(info)
                os.ftruncate(lock, 0)
                os.unlink(digest, dir_fd=self._directory)
                os.fsync(self._directory)
                if files and size >= info.st_size:
                    self._record(lock, scanned, files - 1, size - info.st_size)
            except FileNotFoundError:
                pass

    def old_digests(
        self, *, min_age_seconds: int, limit: int, after: str | None = None
    ) -> tuple[str, ...]:
        if not 3600 <= min_age_seconds or not 1 <= limit <= 100:
            raise ArtifactError("invalid collection budget")
        with self.exclusive():
            cutoff = time.time() - min_age_seconds
            candidates = (
                name
                for name, info in self._entries()
                if DIGEST.fullmatch(name) and info.st_mtime < cutoff and (not after or name > after)
            )
            return tuple(nsmallest(limit, candidates))

    def clean_temporary(self, *, min_age_seconds: int = 86400, limit: int = 100) -> int:
        if min_age_seconds < 3600 or not 1 <= limit <= 100:
            raise ArtifactError("invalid collection budget")
        with self.exclusive() as lock:
            now = time.time()
            cutoff = now - min_age_seconds
            names = []
            files = size = 0
            for name, info in self._entries():
                if len(names) < limit and TEMP.fullmatch(name) and info.st_mtime < cutoff:
                    names.append(name)
                else:
                    files += 1
                    size += info.st_size
            if names:
                os.ftruncate(lock, 0)
                for name in names:
                    os.unlink(name, dir_fd=self._directory)
                os.fsync(self._directory)
            self._record(lock, int(now), files, size)
            return len(names)
