"""What each object file of a build was compiled from: its source, and every file that source includes.

The build records it when it compiles, so that it knows what to compile again: Ninja in its dependency log, and Make
in a file beside each object file. Nothing is compiled or preprocessed to find it out.
"""

import re
import subprocess
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path

from .build import Target, uses_ninja

# Where `ninja -t deps` starts the entry of an output: `a.cpp.o: #deps 3, deps mtime 1797158565 (VALID)`.
NINJA_ENTRY = re.compile(r"(?P<output>.+): #deps \d+")
# A name in a make rule: what stands between unescaped spaces.
MAKE_WORD = re.compile(r"(?:\\.|[^\s\\])+")
# What the dependency file of an object file is called: the object file's name and `.d`.
DEPFILE_SUFFIX = ".d"
OBJECT_SUFFIXES = (".o", ".obj")


def ninja_deps(text: str) -> dict[str, list[str]]:
    """What `ninja -t deps` prints: each output of the build, and the files it was built from."""
    found: dict[str, list[str]] = {}
    current: list[str] = []
    for line in text.splitlines():
        entry = None if line.startswith(" ") else NINJA_ENTRY.match(line)
        if entry is not None:
            current = found.setdefault(entry.group("output"), [])
        elif line.strip():
            current.append(line.strip())
    return found


def make_rules(text: str) -> dict[str, list[str]]:
    """The rules of a dependency file in the syntax of make: each target and its prerequisites."""
    found: dict[str, list[str]] = {}
    for line in text.replace("\\\n", " ").splitlines():
        # A name can hold a colon, as `C:/project/a.hpp` does: one that a space follows ends the target, and
        # without such a one the last colon of the line does.
        target, colon, prerequisites = line.partition(": ") if ": " in line else line.rpartition(":")
        if colon and not line.startswith("#"):
            found[target.strip()] = [word.replace("\\ ", " ") for word in MAKE_WORD.findall(prerequisites)]
    return found


def _from_ninja(build_dir: Path, ninja: str) -> dict[Path, frozenset[Path]]:
    try:
        text = subprocess.run(
            [ninja, "-C", str(build_dir), "-t", "deps"], check=True, capture_output=True, text=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return {}
    return {
        build_dir / output: frozenset((build_dir / name).resolve() for name in names)
        for output, names in ninja_deps(text).items()
    }


def _from_depfiles(build_dir: Path) -> dict[Path, frozenset[Path]]:
    found: dict[Path, frozenset[Path]] = {}
    for depfile in build_dir.rglob(f"*{DEPFILE_SUFFIX}"):
        compiled = depfile.with_suffix("")
        if compiled.suffix not in OBJECT_SUFFIXES:
            continue
        # The file holds the rule of its object file, and names it as seen from the folder make compiled it in.
        names = next(iter(make_rules(depfile.read_text(errors="replace")).values()), [])
        found[compiled] = frozenset((build_dir / name).resolve() for name in names)
    return found


def compiled_from(build_dir: Path, cache: Mapping[str, str]) -> dict[Path, frozenset[Path]]:
    """Each object file of the build in `build_dir` and the files it was compiled from, as the build recorded them.

    `cache` holds the entries of the build's `CMakeCache.txt`. A build that recorded nothing gives nothing.
    """
    build_dir = build_dir.resolve()
    if uses_ninja(cache):
        return _from_ninja(build_dir, cache.get("CMAKE_MAKE_PROGRAM", "ninja"))
    return _from_depfiles(build_dir)


def units_by_target(targets: Iterable[Target], compiled: Mapping[Path, frozenset[Path]]) -> dict[str, Counter[Path]]:
    """For each target, every file that one of its object files was compiled from, and how many of them were.

    That many translation units a change to the file compiles again when the target is built.
    """
    return {
        target.name: Counter(
            file
            for compiled_object, files in compiled.items()
            if target.objects in compiled_object.parents
            for file in files
        )
        for target in targets
    }


def headers_of_test_programs(
    targets: Mapping[str, Target], tests: Collection[str], files: Mapping[str, frozenset[Path]], top: Path
) -> frozenset[Path]:
    """The headers that are part of the test programs, which are the targets named in `tests`.

    `files` holds what each target was compiled from. A target lists its sources, but not the headers they include,
    and a header may as well be the code under test: a library that is all headers is included by nothing but its
    tests. So a header counts as part of the tests only where the layout of the project says so. It sits in a folder
    beside a source of a test program that includes it; nothing but test programs includes it; and that folder is not
    `top`, the root of the project, nor one that holds a source of a target of another kind.
    """
    others = [target for name, target in targets.items() if name not in tests]
    listed = {source for target in targets.values() for source in target.sources}
    used_by_others = {file for target in others for file in files.get(target.name, ())}
    shared_folders = {source.parent for target in others for source in target.sources} | {top}
    programs = [targets[name] for name in tests if name in targets]
    beside_their_sources = {
        file
        for program in programs
        for file in _beside_the_sources(program, files.get(program.name, frozenset()))
        if file.parent not in shared_folders
    }
    return frozenset(beside_their_sources - listed - used_by_others)


def _beside_the_sources(target: Target, compiled: Iterable[Path]) -> list[Path]:
    """The files among `compiled` that sit in a folder of one of the sources of `target`."""
    folders = {source.parent for source in target.sources}
    return [file for file in compiled if file.parent in folders]
