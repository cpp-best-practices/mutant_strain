"""What the build folder must provide before strain can mutation test at all; unlike safety nets, none can be ignored."""

import re
from collections.abc import Sequence

from . import NAME
from .build import CompileCommand, CompilerIdentity, version_text

SOURCE_BASED_COVERAGE = (
    "the build uses Clang source-based coverage (-fprofile-instr-generate/-fcoverage-mapping), which the gcov backend "
    "cannot read; build with --coverage instead so the tests write .gcda files"
)
GCOV_MISSING = f"gcov was not found on PATH; {NAME} reads the coverage of every test with gcov"
GCOV_VERSION = re.compile(r"LLVM version (\d[\w.]*)|(\d+\.\d+(?:\.\d+)?)\s*$")
CMAKE_MISSING = f"cmake was not found on PATH; {NAME} builds every mutant with `cmake --build`"
CMAKE_VERSION = re.compile(r"cmake version (\d+)\.(\d+)")
# Since this version one `cmake --build` takes several targets, which is how all the programs of a mutant are built.
FIRST_CMAKE_WITH_SEVERAL_TARGETS = (3, 15)


def flags_variables(commands: Sequence[CompileCommand]) -> list[str]:
    """The CMake variables that hold the compiler flags of the languages `commands` compile; C++ when there are none."""
    languages = {"C" if command.is_c() else "CXX" for command in commands} or {"CXX"}
    return [f"CMAKE_{language}_FLAGS" for language in sorted(languages)]


def no_coverage(commands: Sequence[CompileCommand]) -> str:
    return (
        "no project translation unit is built with coverage instrumentation; add --coverage to "
        f"{', '.join(flags_variables(commands))} and CMAKE_EXE_LINKER_FLAGS: {NAME} only mutates the lines a test "
        "executes, and without coverage it sees none, so it would mutate nothing and report a pass"
    )


def coverage_problem(commands: Sequence[CompileCommand]) -> str | None:
    if any(command.has_gcov_instrumentation() for command in commands):
        return None
    if any(command.has_source_based_coverage() for command in commands):
        return SOURCE_BASED_COVERAGE
    return no_coverage(commands)


def gcov_version_text() -> str | None:
    return version_text("gcov")


def cmake_problem(printed: str | None) -> str | None:
    """Why the cmake that `printed` this for its version cannot build the mutants, or None when it can."""
    if printed is None:
        return CMAKE_MISSING
    version = CMAKE_VERSION.search(printed)
    if version is None:
        lines = printed.splitlines()
        return f"the version of cmake cannot be read from what `cmake --version` prints: {lines[0] if lines else 'nothing'}"
    if (int(version[1]), int(version[2])) >= FIRST_CMAKE_WITH_SEVERAL_TARGETS:
        return None
    needed = ".".join(str(part) for part in FIRST_CMAKE_WITH_SEVERAL_TARGETS)
    return (
        f"cmake is version {version[1]}.{version[2]}, and {NAME} needs CMake {needed} or later: it builds all the "
        "programs that test a mutant with one `cmake --build`, which older versions cannot do"
    )


def gcov_identity(version_text: str) -> CompilerIdentity | None:
    for line in version_text.splitlines():
        match = GCOV_VERSION.search(line.strip())
        if match is not None:
            llvm_version, gnu_version = match.groups()
            return CompilerIdentity("Clang", llvm_version) if llvm_version else CompilerIdentity("GNU", gnu_version)
    return None


def _family(compiler_id: str) -> str:
    return "Clang" if compiler_id.endswith("Clang") else compiler_id


def _major(version: str) -> str:
    return version.partition(".")[0]


def gcov_problem(compiler: CompilerIdentity | None, version_text: str | None) -> str | None:
    if version_text is None:
        return GCOV_MISSING
    gcov = gcov_identity(version_text)
    if compiler is None or gcov is None:
        return None
    if _family(compiler.id) == gcov.id and _major(compiler.version) == _major(gcov.version):
        return None
    return (
        f"gcov is {gcov.id} {gcov.version} but the project is compiled by {compiler.id} {compiler.version}; gcov can "
        f"only read the .gcda files of its own compiler and version, so put {_matching_gcov(compiler)} first on PATH"
    )


def _matching_gcov(compiler: CompilerIdentity) -> str:
    major = _major(compiler.version)
    if _family(compiler.id) == "Clang":
        return f"a `gcov` that runs `llvm-cov-{major} gcov`"
    return f"gcov-{major}"


def no_coverage_data(test: str, commands: Sequence[CompileCommand]) -> str:
    return (
        f"test {test} passed but no coverage data was written for any project source; add --coverage to "
        f"CMAKE_EXE_LINKER_FLAGS and CMAKE_SHARED_LINKER_FLAGS as well as {' and '.join(flags_variables(commands))}: "
        f"without .gcda files {NAME} sees no executed lines, so it would mutate nothing and report a pass"
    )


def prerequisite_problems(
    commands: Sequence[CompileCommand], compiler: CompilerIdentity | None, gcov: str | None, cmake: str | None
) -> list[str]:
    """What keeps a run from starting, given what `gcov` and `cmake` print for their versions."""
    found = (coverage_problem(commands), gcov_problem(compiler, gcov), cmake_problem(cmake))
    return [problem for problem in found if problem is not None]
