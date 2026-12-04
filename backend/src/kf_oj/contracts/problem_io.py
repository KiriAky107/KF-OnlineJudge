from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from kf_oj.contracts.judging import WireModel

IOMode = Literal["stdio", "file"]
PROGRAM_EXTENSIONS = {
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".h",
    ".hpp",
    ".py",
    ".pyc",
    ".java",
    ".class",
    ".exe",
    ".o",
    ".obj",
    ".jar",
}


def validate_io_filename(name: str) -> str:
    lower = name.lower()
    if (
        name == "."
        or ".." in name
        or lower in {"main", "a.out"}
        or lower.endswith(tuple(PROGRAM_EXTENSIONS))
    ):
        raise ValueError("IO filename conflicts with a path or program artifact")
    return name


IOFilename = Annotated[
    str,
    Field(strict=True, pattern=r"^[A-Za-z0-9._-]{1,64}$"),
    AfterValidator(validate_io_filename),
]


class ProblemIO(WireModel):
    io_mode: IOMode = Field(default="stdio", exclude_if=lambda value: value == "stdio")
    input_file: IOFilename | None = Field(default=None, exclude_if=lambda value: value is None)
    output_file: IOFilename | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_file_io(self) -> Self:
        if self.io_mode == "file":
            if not self.input_file or not self.output_file:
                raise ValueError("file IO requires both filenames")
            if self.input_file.lower() == self.output_file.lower():
                raise ValueError("file IO requires distinct filenames")
        elif self.input_file is not None or self.output_file is not None:
            raise ValueError("stdio does not take filenames")
        return self
