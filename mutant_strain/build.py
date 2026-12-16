"""The compilation database, `-fsyntax-only` pre-checks and incremental rebuilds."""

import itertools
import json
import os
import re
import shlex
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import NAME
from .ctest import offline
from .operator_sites import Preprocessing

# Flags that write files; each is followed by its argument unless it is attached (`-MFdeps.d`).
OUTPUT_FLAGS_WITH_ARGUMENT = frozenset({"-o", "-MF", "-MT", "-MQ"})
OUTPUT_FLAGS = frozenset({"-c", "-MD", "-MMD"})
SOURCE_BASED_COVERAGE_FLAGS = frozenset({"-fprofile-instr-generate", "-fcoverage-mapping"})
CMAKE_TRUE_VALUES = frozenset({"1", "ON", "YES", "TRUE", "Y"})
# What `-x` calls C, and the file names a C compiler driver takes for C.
C_LANGUAGES = frozenset({"c", "c-header", "cpp-output"})
C_SUFFIXES = frozenset({".c", ".i"})
# The options that name a folder of headers, attached (`-Iinclude`) or followed by it.
INCLUDE_OPTIONS = ("-I", "-iquote", "-isystem", "-idirafter")
# What a compiler prints for an object-like macro with `-dM`: its name, and its value after a space.
DEFINED_MACRO = re.compile(r"#define (\w+)(?: (.*))?")
# Options followed by an argument that the compiler must not see when it says which macros it defines: a language,
# which `-dM` gives itself, and headers to include first, whose include guards and macros are no options of the build.
NOT_FOR_MACROS = frozenset({"-x", "-include", "-imacros"})
COMPILER_SETTING = re.compile(r'set\((CMAKE_CXX_COMPILER_(?:ID|VERSION)) "([^"]*)"\)')
FILE_API_CLIENT = f"client-{NAME}"
FILE_API_CODEMODEL = "codemodel-v2"


@dataclass(frozen=True, slots=True)
class CompileCommand:
    directory: Path
    file: Path
    arguments: tuple[str, ...]

    def syntax_only_arguments(self) -> list[str]:
        kept: list[str] = []
        skip_next = False
        for argument in self.arguments:
            if skip_next:
                skip_next = False
            elif argument in OUTPUT_FLAGS_WITH_ARGUMENT:
                skip_next = True
            elif argument not in OUTPUT_FLAGS and not argument.startswith(("-MF", "-MT", "-MQ")):
                kept.append(argument)
        return [*kept, "-fsyntax-only"]

    def is_c(self) -> bool:
        """Whether this unit is compiled as C and not as C++.

        The last `-x` decides. Without one, or after `-x none`, a C++ compiler driver compiles every source as C++,
        and a C compiler driver goes by the name of the file.
        """
        chosen = list(self._language_options())
        if chosen and chosen[-1] != "none":
            return chosen[-1] in C_LANGUAGES
        return self.file.suffix in C_SUFFIXES and not self._has_cxx_driver()

    def _language_options(self) -> Iterator[str]:
        """The argument of each `-x`, attached (`-xc`) or not (`-x c`), in order."""
        for previous, argument in itertools.pairwise(self.arguments):
            if previous == "-x":
                yield argument
            elif argument.startswith("-x") and len(argument) > 2:
                yield argument[2:]

    def _has_cxx_driver(self) -> bool:
        """Whether a C++ compiler driver, such as `g++-15` or `clang++`, runs: the words before the first option."""
        words = itertools.takewhile(lambda argument: not argument.startswith("-"), self.arguments)
        return any("++" in Path(word).name for word in words)

    def preprocessing(self, file: Path) -> Preprocessing | None:
        """What the preprocessor is given for `file`, the source of this command or a header that the source includes.

        None when the compiler cannot say which macros it defines.
        """
        definitions = self.defined_macros()
        if definitions is None:
            return None
        return Preprocessing((file.parent, *self.include_dirs()), definitions, self.is_c())

    def include_dirs(self) -> list[Path]:
        """The folders that the options of this command name for headers, in their order."""
        folders: list[str] = []
        # The first argument runs the compiler, and is no option.
        for previous, argument in itertools.pairwise(self.arguments):
            if previous in INCLUDE_OPTIONS:
                folders.append(argument)
                continue
            option = next((option for option in INCLUDE_OPTIONS if argument.startswith(option)), None)
            if option is not None and argument != option:
                folders.append(argument.removeprefix(option))
        return [(self.directory / folder).resolve() for folder in folders]

    def defined_macros(self) -> tuple[str, ...] | None:
        """Each object-like macro that the compiler defines with the options of this command, as `-DNAME=VALUE`.

        The compiler prints them for an empty source of the language of this unit; None when it cannot be run.
        """
        language = "c" if self.is_c() else "c++"
        arguments = [*self._options_for_macros(), "-x", language, "-dM", "-E", "-"]
        try:
            completed = subprocess.run(
                arguments, cwd=self.directory, input="", capture_output=True, text=True, errors="replace", check=False
            )
        except OSError:
            return None
        if completed.returncode != 0:
            return None
        macros = (DEFINED_MACRO.fullmatch(line) for line in completed.stdout.splitlines())
        return tuple(f"-D{macro[1]}={macro[2] or ''}" for macro in macros if macro is not None)

    def _options_for_macros(self) -> list[str]:
        """The options of the `-fsyntax-only` command without the source and without what `NOT_FOR_MACROS` names."""
        arguments = self.syntax_only_arguments()[:-1]
        kept = (
            argument
            for previous, argument in itertools.pairwise(arguments)
            if previous not in NOT_FOR_MACROS
            and argument not in NOT_FOR_MACROS
            and not argument.startswith("-x")
            and (self.directory / argument).resolve() != self.file
        )
        # The first argument runs the compiler.
        return [arguments[0], *kept]

    def has_gcov_instrumentation(self) -> bool:
        arguments = self.arguments
        return "--coverage" in arguments or ("-fprofile-arcs" in arguments and "-ftest-coverage" in arguments)

    def has_source_based_coverage(self) -> bool:
        return any(argument in SOURCE_BASED_COVERAGE_FLAGS for argument in self.arguments)

    def syntax_errors(self) -> str | None:
        """The compiler's diagnostics when `-fsyntax-only` rejects the source, or None when it passes."""
        completed = subprocess.run(
            self.syntax_only_arguments(), cwd=self.directory, capture_output=True, text=True, errors="replace"
        )
        return None if completed.returncode == 0 else completed.stdout + completed.stderr


def _command_from_entry(entry: Mapping[str, Any]) -> CompileCommand:
    directory = Path(entry["directory"])
    arguments = entry["arguments"] if "arguments" in entry else shlex.split(entry["command"])
    return CompileCommand(
        directory=directory,
        file=(directory / entry["file"]).resolve(),
        arguments=tuple(arguments),
    )


class CompilationDatabase:
    def __init__(self, commands: Iterable[CompileCommand]) -> None:
        self.commands = list(commands)
        self._by_file = {command.file: command for command in self.commands}

    @classmethod
    def from_entries(cls, entries: Iterable[Mapping[str, Any]]) -> "CompilationDatabase":
        return cls(_command_from_entry(entry) for entry in entries)

    @classmethod
    def load(cls, build_dir: Path) -> "CompilationDatabase":
        path = build_dir / "compile_commands.json"
        if not path.is_file():
            raise FileNotFoundError(f"{path} not found; configure with -DCMAKE_EXPORT_COMPILE_COMMANDS=ON")
        return cls.from_entries(json.loads(path.read_text()))

    def command_for(self, file: Path) -> CompileCommand | None:
        return self._by_file.get(file.resolve())


def _generator(cache: Mapping[str, str]) -> str:
    return cache.get("CMAKE_GENERATOR", "")


def uses_ninja(cache: Mapping[str, str]) -> bool:
    """Whether the build folder with the entries `cache` in its `CMakeCache.txt` is built by Ninja."""
    return _generator(cache).startswith("Ninja")


def generator_warning(cache: Mapping[str, str]) -> str | None:
    """Why the build folder's generator slows every mutant's rebuild, or None for Ninja, which rebuilds fastest."""
    if uses_ninja(cache):
        return None
    generator = _generator(cache)
    return (
        f"the build folder uses the {generator or 'unknown'} generator; each mutant rebuilds faster with Ninja "
        "(reconfigure a fresh build folder with -G Ninja)"
    )


def _sets_make_jobs(makeflags: str) -> bool:
    return any(flag.startswith(("-j", "--jobs")) for flag in makeflags.split())


def parallel_jobs(cache: Mapping[str, str], environ: Mapping[str, str], cpu_count: int | None) -> int | None:
    """The `--parallel` level for a make build that would otherwise build serially, or None to leave it alone.

    Respects a level the user chose with `CMAKE_BUILD_PARALLEL_LEVEL` or `MAKEFLAGS`.
    """
    generator = _generator(cache)
    if not generator.endswith("Makefiles") or generator.startswith("NMake"):
        return None
    if "CMAKE_BUILD_PARALLEL_LEVEL" in environ or _sets_make_jobs(environ.get("MAKEFLAGS", "")):
        return None
    return cpu_count


def version_text(program: str) -> str | None:
    """What `program` prints when it is asked for its version; None when it cannot be run or fails."""
    try:
        return subprocess.run([program, "--version"], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def build_command(build_dir: Path, targets: Sequence[str] = (), jobs: int | None = None) -> list[str]:
    """The one call that builds `targets` and what they depend on, or the whole build folder when there are none.

    One call for all of them, because the build tool then compiles for them side by side: a call for each would
    leave processors idle while a target with one large source compiles.
    """
    command = ["cmake", "--build", str(build_dir)]
    if targets:
        command += ["--target", *targets]
    if jobs is not None:
        command += ["--parallel", str(jobs)]
    return command


def _discard(line: str) -> None:
    pass


def build(
    build_dir: Path,
    targets: Sequence[str] = (),
    on_output: Callable[[str], None] = _discard,
    jobs: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Builds `targets` and what they depend on, or the whole build folder when there are none.

    Passes each line the build prints to `on_output` as it arrives. The steps of the build get the variables of
    `environ` on top of the environment.
    """
    with subprocess.Popen(
        build_command(build_dir, targets, jobs),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        errors="replace",  # which also makes the output text
        env={**offline(os.environ), **(environ or {})},
    ) as process:
        try:
            for line in process.stdout or ():
                on_output(line.rstrip("\n"))
        except BaseException:
            process.kill()
            raise
    return process.returncode == 0


# How long until a source that is not yet newer than the last build is stamped again.
STAMP_POLL_SECONDS = 0.001


def nanoseconds(path: Path) -> int:
    """When `path` was last written, as finely as the file system keeps it."""
    return path.stat().st_mtime_ns


def whole_seconds(path: Path) -> int:
    """When `path` was last written, in whole seconds: all that the make macOS ships (GNU make 3.81) compares."""
    return int(path.stat().st_mtime)


NINJA_VERSION = re.compile(r"(\d+)\.(\d+)")
# Ninja compares the times of files to the nanosecond since this version, and in whole seconds before it.
FIRST_NINJA_WITH_FINE_TIMES = (1, 9)


def ninja_version(program: str) -> tuple[int, int] | None:
    """The version of the Ninja at `program`, or None when it cannot be run or names none."""
    said = version_text(program)
    version = None if said is None else NINJA_VERSION.match(said)
    return None if version is None else (int(version[1]), int(version[2]))


def stamp_for(cache: Mapping[str, str]) -> Callable[[Path], int]:
    """How the build tool of the build folder with the entries `cache` reads the time of a file.

    Any tool but a Ninja that is known to compare more finely is taken to compare whole seconds.
    """
    program = cache.get("CMAKE_MAKE_PROGRAM")
    if not uses_ninja(cache) or program is None:
        return whole_seconds
    version = ninja_version(program)
    return nanoseconds if version is not None and version >= FIRST_NINJA_WITH_FINE_TIMES else whole_seconds


class BuildClock:
    """Makes a source that is written after a build newer than everything the build made.

    A build tool rebuilds what is older than its sources. A source that is written right after a build can get the
    same time as the build's output: file systems stamp in ticks, and some build tools compare whole seconds. The
    tool then skips the rebuild, and the tests run the previous mutant's binary.

    So each build leaves a `mark`, a file written once the build is done, and a source is stamped again until its
    time, as `stamp` reads it, is later than the mark's. Both times come from the file system, so this holds
    however coarse its clock is and however far it is from this machine's.
    """

    def __init__(self, mark: Path, stamp: Callable[[Path], int] = whole_seconds) -> None:
        self.mark = mark
        self.stamp = stamp
        self.built_at: int | None = None

    def build_finished(self) -> None:
        self.mark.parent.mkdir(exist_ok=True)
        self.mark.touch()
        self.built_at = self.stamp(self.mark)

    def make_newer_than_the_build(self, source: Path) -> None:
        """Stamps `source`, which was just written, until the build tool sees that it changed after the last build."""
        while self.built_at is not None and self.stamp(source) <= self.built_at:
            time.sleep(STAMP_POLL_SECONDS)
            os.utime(source)


def _file_api_directory(build_dir: Path) -> Path:
    return build_dir / ".cmake" / "api" / "v1"


# What a test can start or load: an archive is only ever part of one of these.
LINKED_TARGET_TYPES = frozenset({"EXECUTABLE", "SHARED_LIBRARY", "MODULE_LIBRARY"})


@dataclass(frozen=True, slots=True)
class Target:
    name: str
    sources: frozenset[Path]
    # The folder its object files go to, and with them the coverage data of the code they hold.
    objects: Path = Path()
    # The names of the targets it is built from, directly.
    dependencies: frozenset[str] = frozenset()
    is_linked: bool = False


def _target_from_details(details: Mapping[str, Any], source_dir: Path, build_dir: Path) -> Target:
    sources = frozenset((source_dir / source["path"]).resolve() for source in details.get("sources", []))
    folder = (build_dir / details["paths"]["build"]).resolve()
    return Target(
        details["name"],
        sources,
        folder / "CMakeFiles" / f"{details['name']}.dir",
        frozenset(dependency["id"].partition("::@")[0] for dependency in details.get("dependencies", [])),
        details.get("type") in LINKED_TARGET_TYPES,
    )


def built_with(target: Target, targets: Mapping[str, Target]) -> set[str]:
    """The names of `target` and of every target it is built from, directly or not."""
    names = {target.name}
    pending = list(target.dependencies)
    while pending:
        name = pending.pop()
        if name not in names:
            names.add(name)
            pending += targets[name].dependencies if name in targets else ()
    return names


def programs_run(targets: Mapping[str, Target], data_files: Iterable[Path], own: Target | None) -> list[str]:
    """The programs and loadable libraries that wrote `data_files`, coverage data, besides what `own` is built from."""
    already_built = set() if own is None else built_with(own, targets)
    folders = {parent for data_file in data_files for parent in data_file.parents}
    return [
        target.name
        for target in targets.values()
        if target.is_linked and target.name not in already_built and target.objects in folders
    ]


@dataclass(slots=True)
class OtherPrograms:
    """For each test, the programs and loadable libraries it ran besides what its own target is built from.

    A test may start a program other than its own, or load a plugin. A build of the test's target does not rebuild
    those, so a mutant in them would be tested against the code from before it.
    """

    targets: Mapping[str, Target] = field(default_factory=dict)
    by_test: dict[str, list[str]] = field(default_factory=dict)

    def remember(self, test: str, own: Target | None, data_files: Iterable[Path]) -> None:
        """Works out what `test` ran from the coverage data files it left behind."""
        self.by_test[test] = programs_run(self.targets, data_files, own)


def _read_codemodel_artifacts(reply_dir: Path) -> dict[Path, Target]:
    indexes = sorted(reply_dir.glob("index-*.json"))
    if not indexes:
        return {}
    index = json.loads(indexes[-1].read_text())
    codemodel = index.get("reply", {}).get(FILE_API_CLIENT, {}).get(FILE_API_CODEMODEL, {})
    if "jsonFile" not in codemodel:
        return {}
    model = json.loads((reply_dir / codemodel["jsonFile"]).read_text())
    build_dir = Path(model["paths"]["build"])
    source_dir = Path(model["paths"]["source"])
    artifacts: dict[Path, Target] = {}
    for configuration in model["configurations"]:
        for target in configuration["targets"]:
            details = json.loads((reply_dir / target["jsonFile"]).read_text())
            for artifact in details.get("artifacts", []):
                artifacts[(build_dir / artifact["path"]).resolve()] = _target_from_details(
                    details, source_dir, build_dir
                )
    return artifacts


def target_artifacts(build_dir: Path) -> dict[Path, Target]:
    """The target that produces each of the build's files, keyed by absolute path, from the CMake file API.

    Writes a codemodel query and reconfigures the build folder so CMake answers it; empty if that fails.
    """
    query = _file_api_directory(build_dir) / "query" / FILE_API_CLIENT / FILE_API_CODEMODEL
    query.parent.mkdir(parents=True, exist_ok=True)
    query.touch()
    if subprocess.run(["cmake", str(build_dir)], capture_output=True).returncode != 0:
        return {}
    return _read_codemodel_artifacts(_file_api_directory(build_dir) / "reply")


def read_cmake_cache(build_dir: Path) -> dict[str, str]:
    """The `NAME:TYPE=value` entries of `CMakeCache.txt`, keyed by name; empty when there is no cache."""
    cache = build_dir / "CMakeCache.txt"
    if not cache.is_file():
        return {}
    entries: dict[str, str] = {}
    for line in cache.read_text(errors="replace").splitlines():
        if not line or line.startswith(("//", "#")):
            continue
        key, _, value = line.partition("=")
        entries[key.partition(":")[0]] = value
    return entries


def cmake_is_true(value: str) -> bool:
    return value.upper() in CMAKE_TRUE_VALUES or (value.isdigit() and int(value) != 0)


@dataclass(frozen=True, slots=True)
class CompilerIdentity:
    id: str
    version: str


def read_cxx_compiler(build_dir: Path) -> CompilerIdentity | None:
    """The C++ compiler CMake detected, from `CMakeFiles/<cmake version>/CMakeCXXCompiler.cmake`."""
    for path in sorted(build_dir.glob("CMakeFiles/*/CMakeCXXCompiler.cmake"), reverse=True):
        settings = dict(COMPILER_SETTING.findall(path.read_text(errors="replace")))
        if settings.get("CMAKE_CXX_COMPILER_ID"):
            return CompilerIdentity(settings["CMAKE_CXX_COMPILER_ID"], settings.get("CMAKE_CXX_COMPILER_VERSION", ""))
    return None
