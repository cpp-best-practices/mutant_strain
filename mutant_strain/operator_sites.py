"""What every mutation engine reports: where the source spells an operator that has a replacement."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

SOURCE_ENCODING = "utf-8"
SOURCE_ERRORS = "surrogateescape"

_NEWLINE = re.compile("\n")


class EngineError(Exception):
    """A mutation engine is not installed or could not analyze a source."""


@dataclass(frozen=True, slots=True)
class OperatorSite:
    text: str
    line: int
    column: int
    offset: int
    # Whether the operator negates the one operand after it, as in `!ok` and `-size`: a `-` between two subtracts.
    negates: bool = False


@dataclass(frozen=True, slots=True)
class Preprocessing:
    """What the build gives the preprocessor for a source: where it looks for headers, and which macros it defines."""

    # The folder of the source first, where `#include "name"` looks first, then the folders that the build names.
    include_dirs: tuple[Path, ...]
    # Each macro as `-DNAME=VALUE`: those that the compiler defines with the options of the build, `-D` and `-U` too.
    definitions: tuple[str, ...]
    is_c: bool


class ParsingEngine(Protocol):
    """A mutation engine that parses sources, as a module such as cppcheck_engine provides it."""

    def unavailable(self) -> str | None:
        """Why the engine cannot run here, or None when it can."""
        ...

    def operator_sites(self, source: str, preprocessing: Preprocessing | None = None) -> list[OperatorSite]: ...


class LineIndex:
    """Locates operators in a source by one-based line and column, as parsers report them."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.starts = [0, *(newline.end() for newline in _NEWLINE.finditer(source))]
        self.encoded_lines = source.encode(SOURCE_ENCODING, SOURCE_ERRORS).split(b"\n")

    def character_column(self, line: int, byte_column: int) -> int | None:
        """The column, in characters, of what a parser has at `byte_column`, which it counts in UTF-8 bytes."""
        if not 1 <= line <= len(self.encoded_lines) or byte_column < 1:
            return None
        prefix = self.encoded_lines[line - 1][: byte_column - 1]
        return len(prefix.decode(SOURCE_ENCODING, SOURCE_ERRORS)) + 1

    def site_at_byte_column(self, text: str, line: int, byte_column: int, negates: bool) -> OperatorSite | None:
        """The site of `text` at `line` and `byte_column`, or None when the source does not spell `text` there.

        A parser counts the column in UTF-8 bytes rather than characters. `negates` says whether the operator negates
        the one operand after it.
        """
        column = self.character_column(line, byte_column)
        if column is None:
            return None
        offset = self.starts[line - 1] + column - 1
        if self.source[offset : offset + len(text)] != text:
            return None
        return OperatorSite(text, line, column, offset, negates)
