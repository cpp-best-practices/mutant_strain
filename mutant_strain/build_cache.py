"""Mutants known to break the build, remembered across runs of the same commit and build configuration.

Whether a mutant compiles depends only on the sources, which a clean working tree pins to the commit, and on how
they are compiled, which the compilation database records. A cache file is named after both, so a new commit or a
reconfigured build starts an empty cache instead of trusting results that may no longer hold.
"""

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path

from . import NAME
from .mutators import Mutant

CACHE_DIRECTORY = f"{NAME}-cache"
FORMAT_VERSION = 2
FINGERPRINT_LENGTH = 16
# One section of the file for each outcome a build can give without a test running, in the order of the
# constructor's arguments.
SECTIONS = ("build_failures", "compile_time_kills", "warning_rejections")


def cache_path(build_dir: Path, commit: str, compile_database: bytes) -> Path:
    fingerprint = hashlib.sha256(compile_database).hexdigest()[:FINGERPRINT_LENGTH]
    return build_dir / CACHE_DIRECTORY / f"{commit}-{fingerprint}.json"


def _read_document(path: Path) -> dict[str, object]:
    """The cache in `path`; a missing, unreadable or foreign file is an empty cache, never an error."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(document, dict) or document.get("version") != FORMAT_VERSION:
        return {}
    return document


def _read_section(document: Mapping[str, object], section: str) -> dict[str, str]:
    entries = document.get(section)
    if not isinstance(entries, dict):
        return {}
    return {key: detail for key, detail in entries.items() if isinstance(key, str) and isinstance(detail, str)}


class BuildFailureCache:
    """Maps each mutant known not to compile to why; `path` None keeps it in memory for this run only.

    A mutant whose build fails only because a `static_assert` or a constant evaluation fails is killed at compile
    time, a detection rather than invalid code, so it is remembered apart from the build failures. So is a mutant
    that only a warning treated as an error rejects: it is valid code.
    """

    def __init__(
        self,
        path: Path | None = None,
        failures: Mapping[str, str] | None = None,
        compile_time_kills: Mapping[str, str] | None = None,
        warning_rejections: Mapping[str, str] | None = None,
    ) -> None:
        self.path = path
        self._failures = dict(failures or {})
        self._compile_time_kills = dict(compile_time_kills or {})
        self._warning_rejections = dict(warning_rejections or {})

    @classmethod
    def load(cls, path: Path) -> "BuildFailureCache":
        document = _read_document(path)
        return cls(path, *(_read_section(document, section) for section in SECTIONS))

    def __len__(self) -> int:
        return len(self._failures) + len(self._compile_time_kills) + len(self._warning_rejections)

    def failure(self, mutant: Mutant) -> str | None:
        return self._failures.get(mutant.key)

    def compile_time_kill(self, mutant: Mutant) -> str | None:
        return self._compile_time_kills.get(mutant.key)

    def warning_rejection(self, mutant: Mutant) -> str | None:
        return self._warning_rejections.get(mutant.key)

    def add(self, mutant: Mutant, detail: str) -> None:
        """Records the failure and saves at once, so an interrupted run keeps what it learned."""
        self._failures[mutant.key] = detail
        self._save()

    def add_compile_time_kill(self, mutant: Mutant, detail: str) -> None:
        self._compile_time_kills[mutant.key] = detail
        self._save()

    def add_warning_rejection(self, mutant: Mutant, detail: str) -> None:
        self._warning_rejections[mutant.key] = detail
        self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        sections = (self._failures, self._compile_time_kills, self._warning_rejections)
        document = {
            "version": FORMAT_VERSION,
            **{section: dict(sorted(entries.items())) for section, entries in zip(SECTIONS, sections)},
        }
        partial = self.path.with_suffix(".partial")  # pragma: no mutate: the name is gone once the file is renamed
        text = json.dumps(
            document,
            indent=1,
            ensure_ascii=False,  # pragma: no mutate: None, the mutant no test can tell apart, is as false to json
        )
        partial.write_bytes((text + "\n").encode())
        os.replace(partial, self.path)
