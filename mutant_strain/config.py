"""The settings of a project, read from a file in the root of its source tree."""

import fnmatch
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import NAME
from .replacements import OPERATOR_CLASSES

CONFIG_FILE = f"{NAME}.toml"
KNOWN_KEYS = frozenset(
    {"exclude", "not_test_code", "not_vendored", "arid", "assertions", "operators", "safety_nets", "ignore"}
)
# The names of the assertion macros in common use, as patterns. A mutant in a call of one of them loosens or
# tightens the assertion, and a test that passes detects that only when the assertion then fails.
DEFAULT_ASSERTIONS = (
    "assert",
    "Assert",
    "*ASSERT*",
    "CHECK",
    "DCHECK",
    "*_CHECK",
    "*_DCHECK",
    "Expects",
    "Ensures",
    "*_EXPECTS",
    "*_ENSURES",
)


@dataclass(frozen=True, slots=True)
class Config:
    exclude: tuple[str, ...] = ()
    # Files to mutate although they are sources of a program that a test runs, such as an application's own.
    not_test_code: tuple[str, ...] = ()
    # Files that are the project's own although the name of their folder, such as `contrib`, says third-party code.
    not_vendored: tuple[str, ...] = ()
    arid: tuple[str, ...] = ()
    assertions: tuple[str, ...] = DEFAULT_ASSERTIONS
    # The classes of operators that are mutated: see `replacements`.
    operators: tuple[str, ...] = OPERATOR_CLASSES
    safety_nets: Mapping[str, str] = field(default_factory=dict)
    ignored_mutants: frozenset[str] = frozenset()

    def is_excluded(self, relative_path: str) -> bool:
        return _matches_any(relative_path, self.exclude)

    def is_not_test_code(self, relative_path: str) -> bool:
        return _matches_any(relative_path, self.not_test_code)

    def is_not_vendored(self, relative_path: str) -> bool:
        return _matches_any(relative_path, self.not_vendored)


def _matches_any(relative_path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(relative_path, pattern) for pattern in patterns)


def _operator_classes(table: Mapping[str, Any]) -> tuple[str, ...]:
    classes = tuple(table.get("operators", OPERATOR_CLASSES))
    unknown = set(classes) - set(OPERATOR_CLASSES)
    if unknown:
        raise ValueError(
            f"{CONFIG_FILE}: unknown operator class(es): {', '.join(sorted(unknown))}; "
            f"the classes are {', '.join(OPERATOR_CLASSES)}"
        )
    return classes


def _config_from_table(table: Mapping[str, Any]) -> Config:
    unknown = set(table) - KNOWN_KEYS
    if unknown:
        raise ValueError(f"{CONFIG_FILE}: unknown key(s): {', '.join(sorted(unknown))}")
    return Config(
        exclude=tuple(table.get("exclude", ())),
        not_test_code=tuple(table.get("not_test_code", ())),
        not_vendored=tuple(table.get("not_vendored", ())),
        arid=tuple(table.get("arid", ())),
        assertions=tuple(table.get("assertions", DEFAULT_ASSERTIONS)),
        operators=_operator_classes(table),
        safety_nets=dict(table.get("safety_nets", {})),
        ignored_mutants=frozenset(table.get("ignore", {}).get("mutants", ())),
    )


def load_config(source_root: Path) -> Config:
    path = source_root / CONFIG_FILE
    if not path.is_file():
        return Config()
    with path.open("rb") as file:
        return _config_from_table(tomllib.load(file))
