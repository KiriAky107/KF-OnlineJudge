"""Pair bounded OJ files without restoring any archive member to disk."""

import base64
import re
import tempfile
import time
from collections.abc import Mapping

from kf_oj.contracts.problem_maintenance import (
    TEST_FILE_BYTES,
    TEST_UPLOAD_BYTES,
    PreparedTestCases,
    TestFile,
    UploadedTestCase,
)
from kf_oj.infra.artifacts.archive_reader import ArchiveError, ArchiveReader


class TestDataError(ValueError):
    """A safe administrator-facing error. Only validated names may be included."""


def encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def decode(value: str, maximum: int) -> bytes:
    if len(value) > 4 * ((maximum + 2) // 3):
        raise TestDataError("Test file or archive exceeds the byte limit.")
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError:
        raise TestDataError("Invalid base64 test data.") from None
    if len(data) > maximum:
        raise TestDataError("Test file or archive exceeds the byte limit.")
    return data


def _natural_key(name: str):
    return [
        int(part) if index % 2 else part for index, part in enumerate(re.split(r"([0-9]+)", name))
    ]


def pair_names(
    sizes: Mapping[str, int],
    *,
    file_limit: int = TEST_FILE_BYTES,
    total_limit: int = TEST_UPLOAD_BYTES,
):
    if not 1 <= len(sizes) <= 512:
        raise TestDataError("Select files for 1 to 256 test cases.")
    if sum(sizes.values()) > total_limit:
        raise TestDataError(f"Total test data exceeds {total_limit // 1024**2} MiB.")
    groups: dict[str, dict[str, str]] = {}
    for name, size in sizes.items():
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", name):
            raise TestDataError("Unsafe test filename. Use plain ASCII filenames without paths.")
        if size > file_limit:
            raise TestDataError(f"Test file exceeds {file_limit // 1024**2} MiB: {name}")
        stem, _, extension = name.lower().rpartition(".")
        if not stem or extension not in ("in", "out", "ans"):
            raise TestDataError(f"Expected an .in, .out or .ans file: {name}")
        kind = "in" if extension == "in" else "out"
        group = groups.setdefault(stem, {})
        if kind in group:
            raise TestDataError(f"Duplicate input or output: {group[kind]}, {name}")
        group[kind] = name
    ordered = sorted(groups, key=lambda key: (_natural_key(key), key))
    unpaired = [next(iter(groups[key].values())) for key in ordered if len(groups[key]) != 2]
    if unpaired:
        names = ", ".join(unpaired[:8])
        if len(unpaired) > 8:
            names += f" (+{len(unpaired) - 8})"
        raise TestDataError(f"Unpaired test files: {names}")
    return [(groups[key]["in"], groups[key]["out"]) for key in ordered]


def prepare_test_cases(upload) -> PreparedTestCases:
    if (upload.archive is not None) == bool(upload.files):
        raise TestDataError("Select one ZIP archive or a set of test files.")
    if upload.archive is not None:
        raw = decode(upload.archive, TEST_UPLOAD_BYTES)
        try:
            with tempfile.NamedTemporaryFile() as archive:
                archive.write(raw)
                archive.flush()
                reader = ArchiveReader(archive.fileno(), len(raw), deadline=time.monotonic() + 5)
                pairs = pair_names({member.name: member.bytes for member in reader.members})
                files = {
                    name: TestFile(name=name, data=encode(reader.read(name, TEST_FILE_BYTES)))
                    for pair in pairs
                    for name in pair
                }
        except ArchiveError:
            raise TestDataError(
                "Invalid ZIP. Use a flat archive with regular files and no paths or links."
            ) from None
    else:
        files = {}
        sizes = {}
        for file in upload.files:
            if file.name in files:
                raise TestDataError(f"Duplicate test file: {file.name}")
            sizes[file.name] = len(decode(file.data, TEST_FILE_BYTES))
            files[file.name] = file
        pairs = pair_names(sizes)
    return PreparedTestCases(
        cases=tuple(UploadedTestCase(input_file=files[i], output_file=files[o]) for i, o in pairs)
    )


def uploaded_bytes(case: UploadedTestCase):
    files = case.input_file, case.output_file
    data = tuple(decode(file.data, TEST_FILE_BYTES) for file in files)
    sizes = {file.name: len(raw) for file, raw in zip(files, data, strict=True)}
    if pair_names(sizes) != [(files[0].name, files[1].name)]:
        raise TestDataError("Test case requires the matching input and output files in order.")
    return data
