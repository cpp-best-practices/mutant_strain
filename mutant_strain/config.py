"""The settings of a project, read from a file in the root of its source tree."""

import fnmatch
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import NAME

CONFIG_FILE = f"{NAME}.toml"
KNOWN_KEYS = frozenset({"exclude", "not_test_code", "not_vendored", "arid", "safety_nets", "ignore"})


@dataclass(frozen=True, slots=True)
class Config:
    exclude: tuple[str, ...] = ()
    # Files to mutate although they are sources of a program that a test runs, such as an application's own.
    not_test_code: tuple[str, ...] = ()
    # Files that are the project's own although the name of their folder, such as `contrib`, says third-party code.
    not_vendored: tuple[str, ...] = ()
    arid: tuple[str, ...] = ()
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


def _config_from_table(table: Mapping[str, Any]) -> Config:
    unknown = set(table) - KNOWN_KEYS
    if unknown:
        raise ValueError(f"{CONFIG_FILE}: unknown key(s): {', '.join(sorted(unknown))}")
    return Config(
        exclude=tuple(table.get("exclude", ())),
        not_test_code=tuple(table.get("not_test_code", ())),
        not_vendored=tuple(table.get("not_vendored", ())),
        arid=tuple(table.get("arid", ())),
        safety_nets=dict(table.get("safety_nets", {})),
        ignored_mutants=frozenset(table.get("ignore", {}).get("mutants", ())),
    )


def load_config(source_root: Path) -> Config:
    path = source_root / CONFIG_FILE
    if not path.is_file():
        return Config()
    with path.open("rb") as file:
        return _config_from_table(tomllib.load(file))
