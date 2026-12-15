"""Listing and running tests through CTest."""

import json
import math
import os
import re
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Extra time CTest gets to tear a timed-out test down before we kill CTest itself.
KILL_GRACE_SECONDS = 10.0


# The servers that `llvm-symbolizer` asks for debug information before a sanitizer of Clang finishes its report.
# Ubuntu sets the variable in every shell, and a report then takes longer than the timeout of a mutant.
DEBUG_SERVERS = "DEBUGINFOD_URLS"


def offline(environ: Mapping[str, str]) -> dict[str, str]:
    """`environ` for the tests of a run, and for the builds, whose steps may run tests: without the debug servers."""
    return {name: value for name, value in environ.items() if name != DEBUG_SERVERS}


@dataclass(frozen=True, slots=True)
class RunResult:
    returncode: int | None
    output: str
    duration: float
    timed_out: bool


# The properties that name something a test shares with others: a resource it locks, or a fixture it needs, sets up
# or tears down. A fixture's name is kept apart from a lock of the same name.
FIXTURE = "fixture\0"
SHARING_PROPERTIES = {
    "RESOURCE_LOCK": "",
    "FIXTURES_REQUIRED": FIXTURE,
    "FIXTURES_SETUP": FIXTURE,
    "FIXTURES_CLEANUP": FIXTURE,
}


@dataclass(frozen=True, slots=True)
class Scheduling:
    """What CTest respects when it runs a test beside others.

    Each test runs in a `ctest` process of its own, which knows nothing of the others, so the runner has to keep
    apart the tests that CTest would: those that share a `RESOURCE_LOCK` or a fixture, and a `RUN_SERIAL` test.
    """

    locks: frozenset[str] = frozenset()
    alone: bool = False
    processors: int = 1

    def allows(self, other: "Scheduling") -> bool:
        """Whether a test with these properties may run at the same time as one with `other`."""
        return not (self.alone or other.alone or self.locks & other.locks)


def scheduling_of(listing: Mapping[str, Any]) -> dict[str, Scheduling]:
    """The scheduling properties of each test in what `ctest --show-only=json-v1` lists."""
    found: dict[str, Scheduling] = {}
    for test in listing["tests"]:
        properties = {each["name"]: each["value"] for each in test.get("properties", [])}
        locks = frozenset(
            prefix + name for key, prefix in SHARING_PROPERTIES.items() for name in properties.get(key, [])
        )
        found[test["name"]] = Scheduling(
            locks, bool(properties.get("RUN_SERIAL")), int(properties.get("PROCESSORS", 1))
        )
    return found


def _listing(build_dir: Path, *selection: str) -> Any:
    command = ["ctest", "--show-only=json-v1", *selection]
    return json.loads(subprocess.run(command, cwd=build_dir, check=True, capture_output=True, text=True).stdout)


def scheduling(build_dir: Path) -> dict[str, Scheduling]:
    return scheduling_of(_listing(build_dir))


def list_tests(build_dir: Path, include: str | None, exclude: str | None) -> list[str]:
    selection: list[str] = []
    if include is not None:
        selection += ["-R", include]
    if exclude is not None:
        selection += ["-E", exclude]
    return [test["name"] for test in _listing(build_dir, *selection)["tests"]]


def executables_by_test(build_dir: Path) -> dict[str, Path]:
    """The program each test runs, for the tests CTest can resolve a command for."""
    executables: dict[str, Path] = {}
    for test in _listing(build_dir)["tests"]:
        command = test.get("command")
        if command:
            executables[test["name"]] = (build_dir / command[0]).resolve()
    return executables


def run_test(build_dir: Path, name: str, timeout: float) -> RunResult:
    command = [
        "ctest",
        "--verbose",
        "--timeout",
        str(math.ceil(timeout)),
        "-R",
        f"^{re.escape(name)}$",
    ]
    start = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=build_dir,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout + KILL_GRACE_SECONDS,
            env=offline(os.environ),
        )
    except subprocess.TimeoutExpired as expired:
        output = expired.output if isinstance(expired.output, str) else ""
        return RunResult(returncode=None, output=output, duration=time.monotonic() - start, timed_out=True)
    output = completed.stdout + completed.stderr
    return RunResult(
        returncode=completed.returncode,
        output=output,
        duration=time.monotonic() - start,
        timed_out="***Timeout" in output,
    )
