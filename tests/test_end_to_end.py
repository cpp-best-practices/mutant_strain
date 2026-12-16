import contextlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from collections.abc import Callable, Sequence
from pathlib import Path

from mutant_strain import cppcheck_engine, tree_sitter_engine
from mutant_strain.cli import main
from mutant_strain.console import Console
from mutant_strain.mutators import Engine
from mutant_strain.coverage import LineCoverage
from mutant_strain.results import MutantResult, MutantState
from mutant_strain.runner import Runner, RunOptions, RunError, run
from mutant_strain.version import describe

from .tools import OPERATORS_ONLY

FIXTURE = Path(__file__).parent / "fixtures" / "sample_project"
TOOLS = ("cmake", "ctest", "g++", "gcov", "git")
CXX_FLAGS = "--coverage -fsanitize=address,undefined -fno-omit-frame-pointer -D_GLIBCXX_ASSERTIONS -ftrivial-auto-var-init=pattern"
LINKER_FLAGS = "--coverage -fsanitize=address,undefined"


def run_checked(*command: str | Path, cwd: Path) -> None:
    subprocess.run([str(part) for part in command], cwd=cwd, check=True, capture_output=True)


def configure_project(
    root: Path,
    build_dir: Path,
    cxx_flags: str = CXX_FLAGS,
    build_type: str = "Debug",
    linker_flags: str = LINKER_FLAGS,
    generator: str | None = None,
) -> None:
    run_checked("git", "init", "-q", cwd=root)
    run_checked("git", "add", ".", cwd=root)
    run_checked(
        "git", "-c", "user.name=tester", "-c", "user.email=tester@example.com", "commit", "-qm", "fixture", cwd=root
    )
    run_checked(
        "cmake",
        "-S",
        root,
        "-B",
        build_dir,
        f"-DCMAKE_BUILD_TYPE={build_type}",
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        f"-DCMAKE_CXX_FLAGS={cxx_flags}",
        f"-DCMAKE_EXE_LINKER_FLAGS={linker_flags}",
        *(() if generator is None else ("-G", generator)),
        cwd=root,
    )
    run_checked("cmake", "--build", build_dir, cwd=root)


class RecordingConsole(Console):
    def __init__(self) -> None:
        self.transcript = io.StringIO()
        super().__init__(self.transcript, io.StringIO())
        self.evaluated: list[tuple[MutantResult, str, LineCoverage | None]] = []
        self.finished_runs = 0

    def mutant_evaluated(self, result: MutantResult, source: str, line: LineCoverage | None) -> None:
        self.evaluated.append((result, source, line))

    def run_finished(self) -> None:
        self.finished_runs += 1


class LiveConsole(RecordingConsole):
    """Records whether the run reached the point where `--ui live` takes over the terminal."""

    def __init__(self) -> None:
        super().__init__()
        self.took_over = False

    def run(self, work: Callable[[], int]) -> int:
        self.took_over = True
        return super().run(work)


class InterruptingConsole(RecordingConsole):
    """Presses Ctrl-C once `limit` mutants have been evaluated."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    def mutant_evaluated(self, result: MutantResult, source: str, line: LineCoverage | None) -> None:
        super().mutant_evaluated(result, source, line)
        if len(self.evaluated) == self.limit:
            raise KeyboardInterrupt


# A macro from a header that cppcheck, which analyzes each source alone, cannot expand and so cannot parse around.
UNKNOWN_MACRO_DEFINITION = "#define SAMPLE_LOG(value)\n"
# Compilers have the builtin, and cppcheck, which cannot ask them, takes it for missing.
SUPPORTED_MACRO_DEFINITION = f"#if __has_builtin(__builtin_expect)\n{UNKNOWN_MACRO_DEFINITION}#endif\n"
UNKNOWN_MACRO_USE = "\nint logged(int value) { SAMPLE_LOG(value) return value; }\n"
SINGLE_TEST_STATES = [
    (3, "aor", "-", "killed"),
    (7, "ror", "<=", "survived"),
    (7, "ror", ">=", "survived"),
    (11, "lcr", "||", "survived"),
    (13, "aor", "/", "killed_by_sanitizer"),
    (15, "aor", "-", "ignored"),
    # The difference of two pointers: their sum is no valid code, which an engine cannot know without their types.
    (19, "aor", "+", "compile_error"),
]
# cppcheck has those types, so its engine leaves the difference alone.
TYPED_SINGLE_TEST_STATES = SINGLE_TEST_STATES[:-1]


RECOGNISER_HEADER = "[[nodiscard]] bool is_identifier_start(char c);\n"
RECOGNISER_SOURCE = """#include "sample.hpp"

bool is_identifier_start(char c)
{
  return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_';
}
"""
# Weak on purpose: only inputs that must be accepted, none at a limit, none that must be rejected.
RECOGNISER_TEST = """#include "sample.hpp"

int main() { return is_identifier_start('m') && is_identifier_start('M') && is_identifier_start('_') ? 0 : 1; }
"""
OTHER_TESTS_CHECKING_ADD = '#include "sample.hpp"\n\nint main() { return add(1, 1) == 2 ? 0 : 1; }\n'
OTHER_TESTS_CHECKING_NOTHING_SLOWLY = """#include "sample.hpp"
#include <chrono>
#include <thread>

int main()
{
  std::this_thread::sleep_for(std::chrono::seconds(1));
  static_cast<void>(add(1, 1));
  static_cast<void>(clamp_to_zero(5));
  return 0;
}
"""
# The sum is only there to be passed to a call that mutant_strain.toml names as arid; the difference is the result.
ARID_CALL_BESIDE_OTHER_CODE = "\nint difference(int a, int b) { static_cast<void>(offset(a + b)); return a - b; }\n"
# An assertion that the tests never make fail: moving its limit by one changes nothing that a passing test sees.
ASSERTION = """
#include <cassert>
int checked(int value, int limit)
{
  assert(value < limit);
  return value;
}
"""
# A shift by a count that is no constant: the sanitizer checks the count with a branch, and no test that passes takes
# the side of that branch on which the check fails.
CHECKED_BY_A_SANITIZER = """
unsigned shifted(unsigned value, unsigned count)
{
  return (value << count) + 1u;
}
"""
# Bits that are packed, masked and flipped: one operator of each of the classes `sor`, `bor` and `bsr`.
PACKED_BITS = """
unsigned pack(unsigned high, unsigned low)
{
  unsigned word = high << 8;
  word = word | (low & 0xffu);
  word ^= 0x8000u;
  return word;
}
"""
# A loop that counts: one operator of the class `uor` in the step of the loop and one in its body. The index has no
# sign, so stepping it down from 0 ends the loop after one round and is no undefined behaviour.
COUNTED_BITS = """
int count_set(unsigned bits)
{
  int count = 0;
  for (unsigned index = 0; index < 8u; ++index) {
    if ((bits >> index) & 1u) {
      count++;
    }
  }
  return count;
}
"""
# A value that is negated or kept: the two operators of the class `uod`, a `!` and a `-` before their one operand.
MIRRORED = """
int mirrored(int value, bool keep)
{
  if (!keep) {
    return -value;
  }
  return value;
}
"""
# A pointer that is returned, and a function that returns nothing: the classes of statements, `rvr` and `sdl`.
FOUND_AND_ACCUMULATED = """
const char *found(const char *text, bool present)
{
  if (!present) {
    return nullptr;
  }
  return text;
}

void accumulate(int *total, int value)
{
  *total += value;
  *total *= 2;
}
"""
FOUND_AND_ACCUMULATED_DECLARATIONS = (
    "const char *found(const char *text, bool present);\nvoid accumulate(int *total, int value);"
)
# What a test program keeps beside its sources: code that checks, which no target lists as a source.
CHECKS_HEADER = """#ifndef CHECKS_HPP
#define CHECKS_HPP

inline bool same(int actual, int expected) { return actual == expected; }

#endif
"""
# A program of the project itself, which tests start with arguments: it is the code under test, not a test program.
TOOL_SOURCE = """#include "sample.hpp"

#include <cstdlib>

int main(int argc, char** argv)
{
  if (argc != 3) { return 0; }
  return add(std::atoi(argv[1]), std::atoi(argv[2])) == 5 ? 0 : 1;
}
"""
TOOL_TARGET = """
add_executable(tool src/tool.cpp)
target_link_libraries(tool PRIVATE sample)
add_test(NAME tool.adds COMMAND tool 2 3)
add_test(NAME tool.runs COMMAND tool)
"""
# A library of someone else that the project bundles, in a folder whose name says so, and a test that runs it.
BUNDLED_SOURCE = """int twice(int value) { return value + value; }
int thrice(int value) { return value * 3; }
"""
BUNDLED_TEST = """int twice(int value);
int thrice(int value);

int main() { return twice(2) == 4 && thrice(2) == 6 ? 0 : 1; }
"""
BUNDLED_TARGETS = """
add_library(tiny third_party/tiny/tiny.cpp)
add_executable(tiny_tests tests/tiny_tests.cpp)
target_link_libraries(tiny_tests PRIVATE tiny)
add_test(NAME tiny_tests COMMAND tiny_tests)
"""
# As jsoncpp does by default: the build runs the unit tests once their program is linked.
TEST_AS_A_POST_BUILD_STEP = "\nadd_custom_command(TARGET sample_tests POST_BUILD COMMAND sample_tests)\n"
# Either `&&` mutated to `||` is valid C++ that -Wparentheses warns about.
ALL_OF_THREE = "\nbool all(bool a, bool b, bool c) { return a && b && c; }\n"
ALL_OF_THREE_TEST = """#include "sample.hpp"

int main()
{
  int values[] = { 1, 2 };
  if (distance(values, values + 2) != 2) { return 1; }
  return all(true, true, true) ? 0 : 1;
}
"""
# A header that the library and its tests include: a mutant of it compiles a translation unit of each again.
HEADER_OF_TWO_TRANSLATION_UNITS = """#ifndef HALF_HPP
#define HALF_HPP

inline int half(int value) { return value / 2; }

#endif
"""
# What a library that works at compile time is made of: no test executes a line of it, so no coverage data names it.
HEADER_ONLY_EVALUATED_AT_COMPILE_TIME = """#ifndef TWICE_HPP
#define TWICE_HPP

constexpr int twice(int value) { return value * 2; }

#endif
"""
# square is checked only by a static_assert, so no test executes it; distance's `-` mutated to `+` adds two
# pointers, which is invalid code.
COMPILE_TIME_HEADER = "[[nodiscard]] int add(int lhs, int rhs);\n"
COMPILE_TIME_SOURCE = """#include "sample.hpp"

int add(int lhs, int rhs) { return lhs + rhs; }

using Value = int;

constexpr int square(int value) { return value * value; }

constexpr long distance(const Value *first, const Value *last) { return last - first; }

constexpr Value table[] = { 4, 5 };
static_assert(square(3) == 9);
static_assert(distance(table, table + 2) == 2);
"""
COMPILE_TIME_TEST = '#include "sample.hpp"\n\nint main() { return add(2, 3) == 5 ? 0 : 1; }\n'

# A test whose program starts another program, which it neither links nor depends on, to do the work.
HELPER_PROGRAM = (
    '#include "sample.hpp"\n#include <cstdio>\n\nint main() { return std::printf("%d\\n", add(2, 3)) < 0; }\n'
)
HELPER_DRIVER = """#include <cstdio>

int main(int, char **argv)
{
  int sum = 0;
  FILE *helper = popen(argv[1], "r");
  if (helper == nullptr) { return 2; }
  const bool printed = std::fscanf(helper, "%d", &sum) == 1;
  pclose(helper);
  return printed && sum == 5 ? 0 : 1;
}
"""
HELPER_TARGETS = """
add_executable(helper tests/helper.cpp)
target_link_libraries(helper PRIVATE sample)
add_executable(driver tests/driver.cpp)
add_test(NAME drives_helper COMMAND driver $<TARGET_FILE:helper>)
"""


def run_cli(*argv: str) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        exit_code = main(["run", *argv])
    return exit_code, stdout.getvalue(), stderr.getvalue()


@unittest.skipUnless(all(shutil.which(tool) for tool in TOOLS), "needs cmake, ctest, g++, gcov and git")
class EndToEndTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "project"
        shutil.copytree(FIXTURE, self.root)
        self.write_settings()
        self.build_dir = self.tmp / "build"
        self.report_dir = self.tmp / "report"
        self.original_source = (self.root / "src" / "sample.cpp").read_bytes()

    def write_settings(self, settings: str = "", operators: Sequence[str] = OPERATORS_ONLY) -> None:
        """Writes the project's mutant_strain.toml, with the classes `operators` and the other `settings`.

        The tests of the runner keep to the classes of the operators, whose mutants they were written for; those of
        the statements name their own.
        """
        classes = ", ".join(f'"{operator}"' for operator in operators)
        (self.root / "mutant_strain.toml").write_text(f'exclude = ["tests/**"]\noperators = [{classes}]\n{settings}')

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def mutant_states(self) -> list[tuple[int, str, str, str]]:
        report = json.loads((self.report_dir / "report.json").read_text())
        mutants = report["files"]["src/sample.cpp"]["mutants"]
        return [
            (
                mutant["location"]["start"]["line"],
                mutant["mutatorName"],
                mutant["replacement"],
                mutant.get("statusReason", mutant["status"]),
            )
            for mutant in mutants
        ]

    def test_single_test_run(self) -> None:
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = run_cli(
            "--build-dir",
            str(self.build_dir),
            "--report-dir",
            str(self.report_dir),
            "-R",
            "^sample_tests$",
            "--threshold",
            "50",
            "--engine",
            "lexer",
        )

        self.assertEqual(exit_code, 1, stdout)
        self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)
        self.assert_single_test_log(stdout)
        self.assertEqual((self.root / "src" / "sample.cpp").read_bytes(), self.original_source)
        self.assertTrue((self.report_dir / "events.jsonl").is_file())

    def assert_action_items(self, stdout: str) -> None:
        self.assertIn(
            "1. clamp_to_zero() is pseudo-tested: 2 mutants survive in it and none is detected, so nothing checks its "
            "result",
            stdout,
        )
        # `both` has one mutant, which shows a case that no test has and not that nothing checks its result.
        self.assertNotIn("both() is pseudo-tested", stdout)
        self.assertIn("`&&` → `||` survived (not_reached), the only mutant tested in both(): add a test input", stdout)

    def assert_single_test_log(self, stdout: str) -> None:
        self.assertIn("sample_tests   score 40.0%   killed 1  sanitizer 1  timeout 0  survived 3", stdout)
        # Every log starts with the version that wrote it.
        self.assertEqual(stdout.splitlines()[0], f"{describe()} mutation testing for CMake/CTest")
        self.assertIn("✓ working tree is clean", stdout)
        self.assertIn("✓ selected 1 test: sample_tests", stdout)
        self.assertIn("▸ Baseline 1/1: sample_tests", stdout)
        self.assertIn("✓ baseline passed in", stdout)
        self.assertIn("▸ Mutants", stdout)
        self.assertIn("· src/sample.cpp: 7 mutants on 6 lines", stdout)
        self.assertIn("[2/7] survived", stdout)
        self.assertIn("rejected by -fsyntax-only", stdout)
        self.assertIn("✓ sources restored and rebuilt", stdout)
        self.assertIn("mutation score 40.0%   ✗ below --threshold 50%", stdout)
        self.assert_action_items(stdout)
        self.assertIn(f"{self.root.resolve() / 'src' / 'sample.cpp'}:7:13: warning: survived [ror]", stdout)
        self.assertIn("    7 |   if (value < 0) { return 0; }\n      |             ^\n      |             <=\n", stdout)
        self.assertIn("▸ Files", stdout)
        self.assertRegex(stdout, r"src/sample\.cpp\s+40\.0%\s+7 mutants\s+2 detected\s+3 survived")
        self.assertIn("summary.md", stdout)
        self.assertIn(
            "**Mutation score: 40.0%** ❌ below the 50% threshold", (self.report_dir / "summary.md").read_text()
        )
        self.assertIn("clamp_to_zero", (self.report_dir / "index.html").read_text())
        self.assertEqual((self.root / "src" / "sample.cpp").read_bytes(), self.original_source)
        self.assertTrue((self.report_dir / "events.jsonl").is_file())

    def assert_engine_skips_declarators(self, engine: str, states: list[tuple[int, str, str, str]]) -> None:
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = run_cli(
            "--build-dir",
            str(self.build_dir),
            "--report-dir",
            str(self.report_dir),
            "-R",
            "^sample_tests$",
            "--engine",
            engine,
        )

        self.assertEqual(exit_code, 0, stdout)
        self.assertIn(f"✓ mutation engine: {engine}", stdout)
        self.assertEqual(self.mutant_states(), states)

    @unittest.skipUnless(tree_sitter_engine.unavailable() is None, "needs the tree-sitter and tree-sitter-cpp packages")
    def test_tree_sitter_engine(self) -> None:
        self.assert_engine_skips_declarators("tree-sitter", SINGLE_TEST_STATES)

    @unittest.skipUnless(cppcheck_engine.unavailable() is None, "needs cppcheck 2.13 or later on PATH")
    def test_cppcheck_engine(self) -> None:
        self.assert_engine_skips_declarators("cppcheck", TYPED_SINGLE_TEST_STATES)

    def assert_test_code_is_not_mutated(self, engine: str) -> None:
        (self.root / "mutant_strain.toml").unlink()
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = run_cli(
            "--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir), "--engine", engine
        )

        self.assertEqual(exit_code, 0, stdout)
        report = json.loads((self.report_dir / "report.json").read_text())
        self.assertEqual(list(report["files"]), ["src/sample.cpp"])
        self.assertNotIn("tests/sample_tests.cpp:", stdout)
        self.assertIn("· test code of sample_tests, not mutated: tests/sample_tests.cpp", stdout)
        self.assertIn("· test code of other_tests, not mutated: tests/other_tests.cpp", stdout)

    def assert_a_header_of_the_test_program_is_not_mutated(self, generator: str) -> None:
        (self.root / "mutant_strain.toml").unlink()
        (self.root / "tests" / "checks.hpp").write_text(CHECKS_HEADER)
        tests = self.root / "tests" / "sample_tests.cpp"
        tests.write_text(
            '#include "checks.hpp"\n' + tests.read_text().replace("  return 0;", "  return same(add(2, 3), 5) ? 0 : 1;")
        )
        configure_project(self.root, self.build_dir, generator=generator)

        exit_code, stdout, stderr = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout + stderr)
        report = json.loads((self.report_dir / "report.json").read_text())
        self.assertEqual(list(report["files"]), ["src/sample.cpp"])
        self.assertIn("· test code of sample_tests, not mutated: tests/checks.hpp, tests/sample_tests.cpp", stdout)

    def test_a_header_of_the_test_program_is_not_mutated(self) -> None:
        self.assert_a_header_of_the_test_program_is_not_mutated("Unix Makefiles")

    @unittest.skipUnless(shutil.which("ninja"), "needs ninja on PATH")
    def test_a_header_of_the_test_program_is_not_mutated_in_a_ninja_build(self) -> None:
        self.assert_a_header_of_the_test_program_is_not_mutated("Ninja")

    def bundle_a_library(self) -> None:
        (self.root / "third_party" / "tiny").mkdir(parents=True)
        (self.root / "third_party" / "tiny" / "tiny.cpp").write_text(BUNDLED_SOURCE)
        (self.root / "tests" / "tiny_tests.cpp").write_text(BUNDLED_TEST)
        cmake_lists = self.root / "CMakeLists.txt"
        cmake_lists.write_text(cmake_lists.read_text() + BUNDLED_TARGETS)

    def test_mutants_in_a_bundled_library_come_with_a_warning_and_the_line_that_excludes_it(self) -> None:
        self.bundle_a_library()
        configure_project(self.root, self.build_dir)
        for strategy in ("per-test", "per-mutant"):
            with self.subTest(strategy=strategy):
                exit_code, stdout, stderr = self.run_tool_tests("^tiny_tests$", "--strategy", strategy)

                self.assertEqual(exit_code, 0, stdout + stderr)
                self.assertIn("third_party/tiny/tiny.cpp: 2 mutants on 2 lines", stdout)
                self.assertEqual(stderr.count("2 of 2 mutants are in third_party, which looks like bundled"), 1, stderr)
                self.assertIn('add "third_party/**" to exclude in mutant_strain.toml', stderr)

    def test_a_folder_named_as_the_projects_own_is_mutated_without_the_warning(self) -> None:
        self.bundle_a_library()
        config = self.root / "mutant_strain.toml"
        config.write_text(config.read_text() + 'not_vendored = ["third_party/**"]\n')
        configure_project(self.root, self.build_dir)

        exit_code, stdout, stderr = self.run_tool_tests("^tiny_tests$")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertIn("third_party/tiny/tiny.cpp: 2 mutants on 2 lines", stdout)
        self.assertNotIn("bundled", stderr)

    def add_a_tool_that_tests_start(self) -> None:
        (self.root / "src" / "tool.cpp").write_text(TOOL_SOURCE)
        cmake_lists = self.root / "CMakeLists.txt"
        cmake_lists.write_text(cmake_lists.read_text() + TOOL_TARGET)

    def run_tool_tests(self, pattern: str, *options: str) -> tuple[int, str, str]:
        directories = ("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir))
        return run_cli(*directories, "-R", pattern, "--engine", "lexer", *options)

    def test_the_run_says_that_it_sets_aside_the_sources_of_a_program_that_a_test_starts(self) -> None:
        self.add_a_tool_that_tests_start()
        configure_project(self.root, self.build_dir)
        for strategy in ("per-test", "per-mutant"):
            with self.subTest(strategy=strategy):
                exit_code, stdout, stderr = run_cli(
                    "--build-dir",
                    str(self.build_dir),
                    "--report-dir",
                    str(self.report_dir),
                    "-R",
                    r"^tool\.adds$",
                    "--engine",
                    "lexer",
                    "--strategy",
                    strategy,
                )

                self.assertEqual(exit_code, 0, stdout + stderr)
                self.assertIn("· test code of tool, not mutated: src/tool.cpp", stdout)
                report = json.loads((self.report_dir / "report.json").read_text())
                self.assertEqual(list(report["files"]), ["src/sample.cpp"])

    def test_the_settings_name_the_sources_of_a_program_that_are_not_test_code(self) -> None:
        self.add_a_tool_that_tests_start()
        self.write_settings('not_test_code = ["src/tool.*"]\n')
        configure_project(self.root, self.build_dir)

        exit_code, stdout, stderr = self.run_tool_tests(r"^tool\.adds$")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertNotIn("test code of tool", stdout)
        report = json.loads((self.report_dir / "report.json").read_text())
        self.assertEqual(list(report["files"]), ["src/sample.cpp", "src/tool.cpp"])
        self.assertIn("· src/tool.cpp: 2 mutants on 2 lines", stdout)
        self.assertRegex(stdout, r"killed +src/tool\.cpp:8:\d+ \[ror\] `==` → `!=`")

    def test_a_run_that_mutates_nothing_names_what_it_set_aside_as_test_code(self) -> None:
        self.add_a_tool_that_tests_start()
        configure_project(self.root, self.build_dir)

        exit_code, stdout, stderr = self.run_tool_tests(r"^tool\.runs$")

        self.assertEqual(exit_code, 2, stdout + stderr)
        self.assertIn("no mutant was generated for any test", stderr)
        self.assertIn("as test code, because a test runs the program they are built into: src/tool.cpp", stderr)
        self.assertIn("not_test_code", stderr)

    @unittest.skipUnless(cppcheck_engine.unavailable() is None, "needs cppcheck 2.13 or later on PATH")
    def test_cppcheck_engine_does_not_mutate_test_code(self) -> None:
        self.assert_test_code_is_not_mutated("cppcheck")

    def test_lexer_engine_does_not_mutate_test_code(self) -> None:
        self.assert_test_code_is_not_mutated("lexer")

    def use_a_macro_of_the_header(self, definition: str = UNKNOWN_MACRO_DEFINITION) -> None:
        """A source that uses a macro that `definition` in the header defines, which cppcheck reading the source
        alone does not know."""
        header = self.root / "include" / "sample.hpp"
        header.write_text(header.read_text().replace("#define SAMPLE_HPP\n", "#define SAMPLE_HPP\n" + definition))
        source = self.root / "src" / "sample.cpp"
        source.write_text(source.read_text() + UNKNOWN_MACRO_USE)
        configure_project(self.root, self.build_dir)

    def run_sample_tests(self, engine: str, *more: str) -> tuple[int, str, str]:
        return run_cli(
            "--build-dir",
            str(self.build_dir),
            "--report-dir",
            str(self.report_dir),
            "-R",
            "^sample_tests$",
            "--engine",
            engine,
            *more,
        )

    def test_auto_engine_mutates_a_source_cppcheck_cannot_parse_without_a_word_of_cppcheck(self) -> None:
        self.use_a_macro_of_the_header(SUPPORTED_MACRO_DEFINITION)
        engine = Engine.TREE_SITTER if tree_sitter_engine.unavailable() is None else Engine.LEXER

        exit_code, stdout, stderr = self.run_sample_tests("auto")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertIn(f"✓ mutation engine: {engine}", stdout)
        self.assertNotIn("cppcheck", stdout + stderr)
        self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)

    @unittest.skipUnless(cppcheck_engine.unavailable() is None, "needs cppcheck 2.13 or later on PATH")
    def test_cppcheck_engine_stops_at_a_source_it_cannot_parse(self) -> None:
        self.use_a_macro_of_the_header(SUPPORTED_MACRO_DEFINITION)

        exit_code, stdout, stderr = self.run_sample_tests("cppcheck")

        self.assertEqual(exit_code, 2, stdout + stderr)
        self.assertIn("src/sample.cpp: cppcheck cannot parse it, line 22:", stderr)
        self.assertIn("[unknownMacro], with what the build gives the preprocessor; it is read alone", stdout)
        self.assertIn("[unknownMacro], or pass --engine lexer", stderr)

    @unittest.skipUnless(cppcheck_engine.unavailable() is None, "needs cppcheck 2.13 or later on PATH")
    def test_cppcheck_engine_reads_a_source_with_the_headers_of_the_build(self) -> None:
        self.use_a_macro_of_the_header()

        exit_code, stdout, stderr = self.run_sample_tests("cppcheck")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertNotIn("read alone", stdout)
        self.assertEqual(self.mutant_states(), TYPED_SINGLE_TEST_STATES)

    def test_per_test_strategy_combines_results(self) -> None:
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = run_cli(
            *("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir), "--strategy", "per-test")
        )

        self.assertEqual(exit_code, 0, stdout)
        self.assertIn("▸ Test 2/2: other_tests", stdout)
        self.assertIn(
            "· --strategy per-test builds a mutant again for each test that covers it, up to 2 times here", stdout
        )
        self.assertIn("other_tests    score 0.0%   killed 0  sanitizer 0  timeout 0  survived 1", stdout)
        self.assertIn("test other_tests kills nothing", stdout)
        self.assertEqual(self.mutant_states()[0], (3, "aor", "-", "killed"))

    def test_a_test_that_was_not_given_the_mutants_an_earlier_test_killed_has_no_score_of_its_own(self) -> None:
        # Slower than sample_tests, which kills the mutant of add first, and it checks nothing itself.
        (self.root / "tests" / "other_tests.cpp").write_text(OTHER_TESTS_CHECKING_NOTHING_SLOWLY)
        configure_project(self.root, self.build_dir)
        for strategy in (("--strategy", "per-test", "--skip-killed"), ("--strategy", "per-mutant")):
            with self.subTest(strategy=strategy):
                exit_code, stdout, _ = run_cli(
                    "--build-dir",
                    str(self.build_dir),
                    "--report-dir",
                    str(self.report_dir),
                    "--engine",
                    "lexer",
                    *strategy,
                )

                self.assertEqual(exit_code, 0, stdout)
                self.assertIn(
                    "other_tests    score n/a (1 skipped: killed by an earlier test)"
                    "   killed 0  sanitizer 0  timeout 0  survived 2",
                    stdout,
                )
                self.assertIn("sample_tests   score 40.0%   killed 1  sanitizer 1  timeout 0  survived 3", stdout)
                self.assertNotIn("kills nothing", stdout)

    def mutant_events(self) -> list[dict[str, object]]:
        lines = (self.report_dir / "events.jsonl").read_text().splitlines()
        return [event for event in map(json.loads, lines) if event["event"] == "mutant"]

    def run_per_mutant(self, *argv: str) -> tuple[int, str, str]:
        return run_cli(
            "--build-dir",
            str(self.build_dir),
            "--report-dir",
            str(self.report_dir),
            "--engine",
            "lexer",
            "--strategy",
            "per-mutant",
            *argv,
        )

    def test_cost_order_checks_the_same_mutants_as_source_order_with_the_same_results_cheapest_first(self) -> None:
        configure_project(self.root, self.build_dir)
        runs: dict[str, list[dict[str, object]]] = {}
        for order in ("source", "cost"):
            with self.subTest(order=order):
                exit_code, stdout, _ = self.run_per_mutant("--order", order)
                self.assertEqual(exit_code, 0, stdout)
                self.assertRegex(stdout, r"id [0-9a-f]+  ETA \d+s\n")
                runs[order] = self.mutant_events()
                # The same results; which test kills add varies with the baselines, in either order.
                self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)
        checked = {order: sorted({str(event["id"]) for event in events}) for order, events in runs.items()}
        self.assertEqual(checked["cost"], checked["source"])
        self.assertEqual([event["line"] for event in runs["source"]][0], 3)
        # Both tests cover add, the other mutants only sample_tests, so the mutant of add costs the most.
        self.assertEqual([event["line"] for event in runs["cost"]][-1], 3)
        # Every result carries the estimated seconds left; none are left after the last mutant.
        self.assertTrue(all(isinstance(event["eta"], float) for event in runs["cost"]), runs["cost"])
        self.assertEqual(runs["cost"][-1]["eta"], 0.0)

    def test_per_mutant_strategy_builds_each_mutant_once_and_stops_at_the_first_kill(self) -> None:
        (self.root / "tests" / "other_tests.cpp").write_text(OTHER_TESTS_CHECKING_ADD)
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = self.run_per_mutant()

        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)
        self.assertIn("· src/sample.cpp: 7 mutants on 6 lines", stdout)
        # Both tests cover add, so its mutant costs the most and runs last.
        self.assertIn("[7/7] killed", stdout)
        # Either test may be the one that kills add, so the per-test lines vary; the combined score doesn't.
        self.assertIn("src/sample.cpp   40.0%   7 mutants  2 detected  3 survived", stdout)
        self.assertIn("✓ sources restored and rebuilt", stdout)
        # Both tests kill the mutant of add; whichever runs first is the only one to run.
        add = [event["test"] for event in self.mutant_events() if event["line"] == 3]
        self.assertEqual(len(add), 1, add)
        self.assertEqual((self.root / "src" / "sample.cpp").read_bytes(), self.original_source)

    def test_per_mutant_strategy_runs_the_fastest_covering_test_first(self) -> None:
        (self.root / "tests" / "other_tests.cpp").write_text(OTHER_TESTS_CHECKING_ADD)
        sample_tests = self.root / "tests" / "sample_tests.cpp"
        sample_tests.write_text(
            "#include <chrono>\n#include <thread>\n"
            + sample_tests.read_text().replace(
                "int main()\n{\n", "int main()\n{\n  std::this_thread::sleep_for(std::chrono::seconds(1));\n", 1
            )
        )
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = self.run_per_mutant()

        self.assertEqual(exit_code, 0, stdout)
        # sample_tests is selected first, but other_tests is faster and kills the mutant of add on its own.
        add = [event["test"] for event in self.mutant_events() if event["line"] == 3]
        self.assertEqual(add, ["other_tests"])
        self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)

    def test_per_mutant_strategy_runs_every_covering_test_of_a_survivor(self) -> None:
        (self.root / "tests" / "sample_tests.cpp").write_text(
            '#include "sample.hpp"\n\nint main() { static_cast<void>(add(1, 1)); return 0; }\n'
        )
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = self.run_per_mutant()

        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual(self.mutant_states(), [(3, "aor", "-", "survived")])
        self.assertEqual(sorted(event["test"] for event in self.mutant_events()), ["other_tests", "sample_tests"])

    def test_jobs_runs_the_covering_tests_of_a_mutant_together_with_the_same_results(self) -> None:
        (self.root / "tests" / "other_tests.cpp").write_text(OTHER_TESTS_CHECKING_ADD)
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = self.run_per_mutant("--jobs", "2")

        self.assertEqual(exit_code, 0, stdout)
        self.assertIn("--jobs 2: up to 2 covering tests of each mutant run at a time", stdout)
        self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)
        # Both tests covering add ran together, and both kill its mutant.
        add = sorted((event["test"], event["state"]) for event in self.mutant_events() if event["line"] == 3)
        self.assertEqual(add, [("other_tests", "killed"), ("sample_tests", "killed")])
        self.assertEqual((self.root / "src" / "sample.cpp").read_bytes(), self.original_source)

    def test_jobs_cannot_be_combined_with_the_per_test_strategy(self) -> None:
        configure_project(self.root, self.build_dir)

        exit_code, _, stderr = run_cli(*("--build-dir", str(self.build_dir), "--strategy", "per-test", "--jobs", "2"))

        self.assertEqual(exit_code, 2)
        self.assertIn("--strategy per-test gives each test a build of its own; leave one of them out", stderr)

    def test_a_second_run_at_the_same_commit_does_not_rebuild_mutants_known_to_break_the_build(self) -> None:
        configure_project(self.root, self.build_dir)
        _, first, _ = self.run_sample_tests("lexer")

        exit_code, second, _ = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, second)
        self.assertIn("✓ build cache: 0 mutants known to break the build at this commit", first)
        self.assertNotIn("known from the cache", first)
        self.assertIn("✓ build cache: 1 mutant known to break the build at this commit", second)
        self.assertEqual(second.count("rejected by -fsyntax-only, known from the cache"), 1)
        self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)
        self.assertEqual((self.root / "src" / "sample.cpp").read_bytes(), self.original_source)

    def test_a_valid_mutant_that_a_warning_of_the_build_rejects_is_told_apart_from_an_invalid_one(self) -> None:
        source = self.root / "src" / "sample.cpp"
        source.write_text(source.read_text() + ALL_OF_THREE)
        header = self.root / "include" / "sample.hpp"
        header.write_text(header.read_text().replace("#endif", "bool all(bool a, bool b, bool c);\n#endif"))
        (self.root / "tests" / "sample_tests.cpp").write_text(ALL_OF_THREE_TEST)
        configure_project(self.root, self.build_dir, cxx_flags=f"{CXX_FLAGS} -Wall -Werror")
        for attempt in ("first", "from the cache"):
            with self.subTest(attempt=attempt):
                exit_code, stdout, _ = self.run_sample_tests("lexer")

                self.assertEqual(exit_code, 0, stdout)
                self.assertEqual(
                    self.mutant_states()[-2:],
                    [(22, "lcr", "||", "rejected_by_warning"), (22, "lcr", "||", "rejected_by_warning")],
                )
                cached = ", known from the cache" if attempt == "from the cache" else ""
                # GCC warns with -Wparentheses, and Clang with the part of it that it calls -Wlogical-op-parentheses.
                rejected = rf"rejected by -Werror=(?:logical-op-)?parentheses{cached}  id "
                self.assertEqual(len(re.findall(rejected, stdout)), 2, stdout)
                self.assertRegex(stdout, r"mutants +\d+ .*compile_error 1  rejected_by_warning 2")
                report = json.loads((self.report_dir / "report.json").read_text())
                statuses = {mutant["status"] for mutant in report["files"]["src/sample.cpp"]["mutants"][-2:]}
                self.assertEqual(statuses, {"CompileError"})
        self.assertEqual(source.read_text().count("a && b && c"), 1)

    def test_an_arid_call_suppresses_its_own_operators_and_not_the_rest_of_its_line(self) -> None:
        source = self.root / "src" / "sample.cpp"
        source.write_text(source.read_text() + ARID_CALL_BESIDE_OTHER_CODE)
        header = self.root / "include" / "sample.hpp"
        header.write_text(header.read_text().replace("#endif", "int difference(int a, int b);\n#endif"))
        tests = self.root / "tests" / "sample_tests.cpp"
        tests.write_text(tests.read_text().replace("  return 0;", "  return difference(5, 3) == 2 ? 0 : 1;"))
        self.write_settings('arid = ["offset"]\n')
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual(self.mutant_states()[-2:], [(22, "aor", "-", "ignored"), (22, "aor", "+", "killed")])
        self.assertRegex(stdout, r"ignored +src/sample\.cpp:22:\d+ .* inside a call that an arid pattern matches")
        self.assertRegex(stdout, r"ignored +src/sample\.cpp:15:\d+ .* line suppressed by a mutate-off comment")

    def add_a_function(
        self,
        definition: str,
        declaration: str,
        check: str,
        settings: str = "",
        operators: Sequence[str] = OPERATORS_ONLY,
    ) -> None:
        """Adds a function to the sample project, with the `check` that its test returns 0 for."""
        source = self.root / "src" / "sample.cpp"
        source.write_text(source.read_text() + definition)
        header = self.root / "include" / "sample.hpp"
        header.write_text(header.read_text().replace("#endif", f"{declaration}\n#endif"))
        tests = self.root / "tests" / "sample_tests.cpp"
        tests.write_text(tests.read_text().replace("  return 0;", f"  return {check} ? 0 : 1;"))
        self.write_settings(settings, operators)
        configure_project(self.root, self.build_dir)

    def use_an_assertion(self, settings: str = "") -> None:
        self.add_a_function(ASSERTION, "int checked(int value, int limit);", "checked(1, 5) == 1", settings)

    def pack_bits(self, operators: Sequence[str] = OPERATORS_ONLY) -> None:
        # The low byte has every bit set, so masking it and filling it give the same word.
        check = "pack(0x12u, 0xffu) == 0x92ffu"
        self.add_a_function(PACKED_BITS, "unsigned pack(unsigned high, unsigned low);", check, operators=operators)

    def test_bitwise_operators_shifts_and_their_assignments_are_mutated(self) -> None:
        self.pack_bits()

        exit_code, stdout, stderr = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertEqual(
            self.mutant_states()[-4:],
            [
                (24, "sor", ">>", "killed"),
                (25, "bor", "&", "killed"),
                (25, "bor", "|", "survived"),
                (26, "bsr", "&=", "killed"),
            ],
        )
        self.assertIn(
            "src/sample.cpp:25 `&` → `|` survived: add a test where `&` and `|` give different results", stdout
        )

    def test_the_operator_classes_of_the_settings_are_the_only_ones_mutated(self) -> None:
        self.pack_bits(("ror", "bsr"))

        exit_code, stdout, stderr = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout + stderr)
        states = self.mutant_states()
        self.assertEqual({operator for _, operator, _, _ in states}, {"ror", "bsr"})
        self.assertEqual(states[-1], (26, "bsr", "&=", "killed"))

    def states_of(self, operator: str) -> tuple[list[tuple[int, str, str, str]], str]:
        """The states of the mutants of the class `operator` in a run of the sample tests, and what the run printed."""
        exit_code, stdout, stderr = self.run_sample_tests("lexer")
        self.assertEqual(exit_code, 0, stdout + stderr)
        return [state for state in self.mutant_states() if state[1] == operator], stdout

    def count_bits(self, check: str) -> tuple[list[tuple[int, str, str, str]], str]:
        """The states of the `uor` mutants of a run on a function that counts bits, with the `check` of its test."""
        self.add_a_function(COUNTED_BITS, "int count_set(unsigned bits);", check)
        return self.states_of("uor")

    def mirror(self, check: str) -> tuple[list[tuple[int, str, str, str]], str]:
        """The states of the `uod` mutants of a run on a function that negates, with the `check` of its test."""
        self.add_a_function(MIRRORED, "int mirrored(int value, bool keep);", check)
        return self.states_of("uod")

    def test_increments_and_decrements_are_mutated(self) -> None:
        # Two of the eight bits are set: a loop that ends after one round counts one of them.
        states, _ = self.count_bits("count_set(0x05u) == 2")

        self.assertEqual(states, [(25, "uor", "--", "killed"), (27, "uor", "--", "killed")])

    def test_an_increment_that_survives_asks_for_the_value_it_updates(self) -> None:
        states, stdout = self.count_bits("count_set(0x05u) != 0")

        self.assertEqual(states, [(25, "uor", "--", "survived"), (27, "uor", "--", "survived")])
        self.assertRegex(stdout, r"src/sample\.cpp:27 `\+\+` → `--` survived[^:\n]*: assert the updated value\n")

    def test_negations_are_mutated(self) -> None:
        states, _ = self.mirror("mirrored(3, false) == -3")

        self.assertEqual(states, [(24, "uod", "!!", "killed"), (25, "uod", "+", "killed")])

    def test_a_negation_that_survives_asks_for_what_it_changes(self) -> None:
        # Zero is its own negative. Both branches are taken, so the survivors are reached.
        states, stdout = self.mirror("mirrored(0, false) == 0 && mirrored(0, true) == 0")

        self.assertEqual(states, [(24, "uod", "!!", "survived"), (25, "uod", "+", "survived")])
        self.assertRegex(
            stdout, r"src/sample\.cpp:24 `!` → `!!` survived[^:\n]*: assert what the negated value decides\n"
        )
        self.assertRegex(stdout, r"src/sample\.cpp:25 `-` → `\+` survived[^:\n]*: assert the computed value\n")

    def found_and_accumulated(self, accumulated: str) -> tuple[list[tuple[int, str, str, str]], str]:
        """The states of the mutants of statements in the two functions that a run adds, and what the run printed.

        The test checks that `found` returns the text that it is given, and that `accumulated` holds of the total.
        """
        check = f'found("a", true) != nullptr && [] {{ int total = 1; accumulate(&total, 2); return {accumulated}; }}()'
        self.add_a_function(FOUND_AND_ACCUMULATED, FOUND_AND_ACCUMULATED_DECLARATIONS, check, operators=("rvr", "sdl"))
        exit_code, stdout, stderr = self.run_sample_tests("lexer")
        self.assertEqual(exit_code, 0, stdout + stderr)
        return [state for state in self.mutant_states() if state[0] > 20], stdout

    def test_returned_values_and_statements_are_mutated(self) -> None:
        # (1 + 2) * 2: without either statement, or without both, the total is another.
        states, _ = self.found_and_accumulated("total == 6")

        self.assertEqual(
            states,
            [
                (27, "rvr", "((void)(text), nullptr)", "killed"),
                (31, "sdl", "{ return;", "killed"),
                (32, "sdl", "if (false) { *total += value; }", "killed"),
                (33, "sdl", "if (false) { *total *= 2; }", "killed"),
            ],
        )

    def test_a_returned_value_or_a_statement_that_survives_asks_for_what_it_does(self) -> None:
        states, stdout = self.found_and_accumulated("total > 0")

        self.assertEqual([state for _, _, _, state in states], ["killed", "survived", "survived", "survived"])
        self.assertRegex(
            stdout,
            r"src/sample\.cpp:31 `\{` → `\{ return;` survived[^:\n]*: "
            r"assert what the function does: a test passes when it does nothing\n",
        )
        self.assertRegex(
            stdout,
            r"src/sample\.cpp:32 `\*total \+= value;` → `if \(false\) \{ \*total \+= value; \}` survived[^:\n]*: "
            r"assert what the statement does: a test passes without it\n",
        )

    def test_a_returned_value_that_survives_asks_for_what_the_function_returns(self) -> None:
        self.add_a_function(
            FOUND_AND_ACCUMULATED,
            FOUND_AND_ACCUMULATED_DECLARATIONS,
            'found("a", true) == found("a", true)',
            operators=("rvr",),
        )

        exit_code, stdout, stderr = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertEqual(
            [state for state in self.mutant_states() if state[0] > 20],
            [(27, "rvr", "((void)(text), nullptr)", "survived")],
        )
        self.assertRegex(
            stdout,
            r"src/sample\.cpp:27 `text` → `\(\(void\)\(text\), nullptr\)` survived[^:\n]*: "
            r"assert what the function returns\n",
        )

    def test_the_mutants_in_an_assertion_are_tested_and_reported_apart(self) -> None:
        self.use_an_assertion()

        exit_code, stdout, _ = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual(self.mutant_states()[-2:], [(25, "ror", "<=", "survived"), (25, "ror", ">=", "killed")])
        # No test makes the assertion fail, so the branch that fails is one the tests do not reach.
        self.assertIn("warning: survived [ror] `<` → `<=` (not_reached, in assert)", stdout)
        self.assertIn(
            "1 survivor in calls of `assert`: a changed assertion that still holds; test that the assertion fails, "
            "or name `assert` under `arid` in mutant_strain.toml to leave its calls unmutated",
            stdout,
        )
        self.assertIn("mutation score 42.9%", stdout)
        self.assertIn("40.0% without the 2 mutants in assertion macros, 1 of which survived", stdout)
        report = json.loads((self.report_dir / "report.json").read_text())
        descriptions = [mutant.get("description") for mutant in report["files"]["src/sample.cpp"]["mutants"]]
        self.assertEqual(descriptions[-3:], [None, "in a call of assert", "in a call of assert"])
        events = [json.loads(line) for line in (self.report_dir / "events.jsonl").read_text().splitlines()]
        in_assertions = [event["line"] for event in events if event.get("assertion") == "assert"]
        self.assertEqual(in_assertions, [25, 25])

    def test_without_assertion_patterns_a_mutant_in_an_assertion_is_reported_as_any_other(self) -> None:
        self.use_an_assertion("assertions = []\n")

        exit_code, stdout, stderr = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertEqual(self.mutant_states()[-2:], [(25, "ror", "<=", "survived"), (25, "ror", ">=", "killed")])
        # The line has no decision that the run knows of, so the branch that no test takes is none it can name.
        self.assertIn("warning: survived [ror] `<` → `<=` (not_detected)", stdout)
        self.assertIn("src/sample.cpp:25 `<` → `<=` survived (not_detected)", stdout)
        for words in ("in assert", "in calls of", "assertion macros"):
            self.assertNotIn(words, stdout)

    def test_the_check_of_a_sanitizer_is_no_branch_that_a_survivor_did_not_reach(self) -> None:
        declaration = "unsigned shifted(unsigned value, unsigned count);"
        self.add_a_function(CHECKED_BY_A_SANITIZER, declaration, "shifted(1u, 2u) != 0u")

        exit_code, stdout, stderr = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertEqual(self.mutant_states()[-2:], [(24, "sor", ">>", "survived"), (24, "aor", "-", "survived")])
        # The line ran and holds no decision: its survivors need an assertion on the value, and no other input.
        self.assertIn("warning: survived [aor] `+` → `-` (not_detected)", stdout)
        # Whatever the line says of the other mutants of the function, the hint is that of the operator.
        hinted = r"src/sample\.cpp:24 `\+` → `-` survived \(not_detected\)[^:\n]*: assert the computed value\n"
        self.assertRegex(stdout, hinted)

    def test_a_mutant_that_a_test_run_by_the_build_itself_detects_is_killed(self) -> None:
        cmake_lists = self.root / "CMakeLists.txt"
        cmake_lists.write_text(cmake_lists.read_text() + TEST_AS_A_POST_BUILD_STEP)
        configure_project(self.root, self.build_dir)
        for strategy in ("per-test", "per-mutant"):
            with self.subTest(strategy=strategy):
                exit_code, stdout, stderr = run_cli(
                    "--build-dir",
                    str(self.build_dir),
                    "--report-dir",
                    str(self.report_dir),
                    "--engine",
                    "lexer",
                    "-R",
                    "^sample_tests$",
                    "--strategy",
                    strategy,
                )

                self.assertEqual(exit_code, 0, stdout + stderr)
                # As when CTest runs the test: the build of each detected mutant fails, but not for a compile error.
                self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)
                self.assertRegex(stdout, r"killed +src/sample\.cpp:3:\d+ .* the build failed when it ran sample_tests")
                # Where the sanitizer's report of line 13 comes from depends on the processor. That mutant divides by
                # zero, which ends the program on x86, so there the build fails with the report. An ARM processor
                # gives 0: the build succeeds and the report is in the run of the test. The state is the same.
                self.assertEqual(stderr.count("warning: the build runs the project's own code"), 1, stderr)
                self.assertEqual((self.root / "src" / "sample.cpp").read_bytes(), self.original_source)

    def test_the_per_mutant_strategy_uses_the_build_cache(self) -> None:
        configure_project(self.root, self.build_dir)
        self.run_sample_tests("lexer")

        exit_code, stdout, _ = self.run_per_mutant()

        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual(stdout.count("rejected by -fsyntax-only, known from the cache"), 1)

    def test_a_new_commit_starts_an_empty_build_cache(self) -> None:
        configure_project(self.root, self.build_dir)
        self.run_sample_tests("lexer")
        run_checked(
            "git",
            "-c",
            "user.name=tester",
            "-c",
            "user.email=tester@example.com",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "next",
            cwd=self.root,
        )

        _, stdout, _ = self.run_sample_tests("lexer")

        self.assertIn("✓ build cache: 0 mutants known to break the build at this commit", stdout)

    def test_no_build_cache_ignores_earlier_runs(self) -> None:
        configure_project(self.root, self.build_dir)
        self.run_sample_tests("lexer")

        _, stdout, _ = run_cli(
            "--build-dir",
            str(self.build_dir),
            "--report-dir",
            str(self.report_dir),
            "-R",
            "^sample_tests$",
            "--engine",
            "lexer",
            "--no-build-cache",
        )

        self.assertIn("--no-build-cache: build failures are remembered for this run only", stdout)
        self.assertNotIn("known from the cache", stdout)
        self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)

    def test_json_ui_prints_only_events(self) -> None:
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = run_cli(
            "--build-dir",
            str(self.build_dir),
            "--report-dir",
            str(self.report_dir),
            "-R",
            "^other_tests$",
            "--ui",
            "json",
        )

        self.assertEqual(exit_code, 0, stdout)
        events = [json.loads(line)["event"] for line in stdout.splitlines()]
        self.assertEqual(events, ["baseline", "mutant", "finished"])

    def test_missing_safety_nets_abort_the_run(self) -> None:
        configure_project(self.root, self.build_dir, cxx_flags="--coverage -fsanitize=address,undefined")

        exit_code, _, stderr = run_cli("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir))

        self.assertEqual(exit_code, 2)
        self.assertIn("stdlib_assertions", stderr)
        self.assertIn("auto_var_init", stderr)
        self.assertIn("add -D_GLIBCXX_ASSERTIONS", stderr)
        self.assertIn("add -ftrivial-auto-var-init=pattern", stderr)

    def test_failed_checks_stop_the_run_before_the_live_tui_takes_over_the_terminal(self) -> None:
        configure_project(self.root, self.build_dir, cxx_flags="--coverage -fsanitize=address,undefined")
        console = LiveConsole()

        with mock.patch("mutant_strain.runner.create_console", return_value=console):
            with self.assertRaisesRegex(RunError, "stdlib_assertions"):
                run(RunOptions(build_dir=self.build_dir, report_dir=self.report_dir), io.StringIO(), io.StringIO())

        self.assertFalse(console.took_over)
        self.assertIn("working tree is clean", console.transcript.getvalue())

    def test_release_build_is_refused_because_ndebug_removes_assertions(self) -> None:
        configure_project(self.root, self.build_dir, build_type="Release")

        exit_code, _, stderr = run_cli("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir))

        self.assertEqual(exit_code, 2)
        self.assertIn("error:", stderr)
        self.assertIn("safety net ndebug fails", stderr)
        self.assertIn("compiles out every assert()", stderr)
        self.assertIn("warning: safety net optimization fails", stderr)

    def test_build_without_coverage_fails_even_when_safety_nets_are_ignored(self) -> None:
        configure_project(
            self.root,
            self.build_dir,
            cxx_flags="-fsanitize=address,undefined",
            linker_flags="-fsanitize=address,undefined",
        )

        exit_code, _, stderr = run_cli(
            "--build-dir",
            str(self.build_dir),
            "--report-dir",
            str(self.report_dir),
            "--safety-nets",
            "ignore",
            "--threshold",
            "50",
        )

        self.assertEqual(exit_code, 2)
        self.assertIn("no project translation unit is built with coverage instrumentation", stderr)
        self.assertIn("cannot be ignored", stderr)

    def test_mutants_rebuild_only_the_target_of_their_test(self) -> None:
        configure_project(self.root, self.build_dir)
        runner = Runner(RunOptions(build_dir=self.build_dir), io.StringIO(), io.StringIO())

        runner.prepare()

        self.assertEqual(runner.target_for("sample_tests"), "sample_tests")
        self.assertEqual(runner.target_for("other_tests"), "other_tests")
        self.assertIsNone(runner.target_for("unknown_test"))

    def test_a_program_the_test_starts_is_rebuilt_with_each_mutant(self) -> None:
        (self.root / "tests" / "helper.cpp").write_text(HELPER_PROGRAM)
        (self.root / "tests" / "driver.cpp").write_text(HELPER_DRIVER)
        with (self.root / "CMakeLists.txt").open("a") as cmake_lists:
            cmake_lists.write(HELPER_TARGETS)
        configure_project(self.root, self.build_dir)

        for strategy in ("per-test", "per-mutant"):
            with self.subTest(strategy=strategy):
                exit_code, stdout, _ = run_cli(
                    *("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir)),
                    *("-R", "^drives_helper$", "--strategy", strategy),
                )

                self.assertEqual(exit_code, 0, stdout)
                self.assertEqual(self.mutant_states(), [(3, "aor", "-", "killed")])

    def test_survivors_reach_the_console_with_their_source_and_line_coverage(self) -> None:
        configure_project(self.root, self.build_dir)
        runner = Runner(
            RunOptions(build_dir=self.build_dir, report_dir=self.report_dir, include="^sample_tests$"),
            io.StringIO(),
            io.StringIO(),
        )
        console = RecordingConsole()
        runner.console = console

        runner.run()

        survivors = [(result, line) for result, _, line in console.evaluated if result.state is MutantState.SURVIVED]
        self.assertTrue(survivors)
        self.assertTrue(all(source.startswith('#include "sample.hpp"') for _, source, _ in console.evaluated))
        clamp = next(line for result, line in survivors if result.mutant.line == 7)
        assert clamp is not None
        self.assertEqual(clamp.count, 1)
        self.assertEqual(console.finished_runs, 1)

    def test_interrupted_run_still_writes_the_reports(self) -> None:
        configure_project(self.root, self.build_dir)
        runner = Runner(
            RunOptions(
                build_dir=self.build_dir, report_dir=self.report_dir, include="^sample_tests$", engine=Engine.LEXER
            ),
            io.StringIO(),
            io.StringIO(),
        )
        console = InterruptingConsole(limit=3)
        runner.console = console

        with self.assertRaises(KeyboardInterrupt):
            runner.run()

        # The most effective classes run first: the two mutants of `ror` and the one of `lcr`, which survive.
        self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES[1:4])
        events = [json.loads(line) for line in (self.report_dir / "events.jsonl").read_text().splitlines()]
        self.assertEqual(events[-1]["event"], "interrupted")
        self.assertEqual(events[-1]["score"], 0.0)
        transcript = console.transcript.getvalue()
        self.assertIn("▸ Survivors (3)", transcript)
        self.assertIn("mutation score 0.0%", transcript)
        self.assertIn("interrupted after", transcript)
        self.assertEqual(console.finished_runs, 0)
        self.assertEqual((self.root / "src" / "sample.cpp").read_bytes(), self.original_source)

    def run_since(self, ref: str) -> tuple[int, str, str]:
        return run_cli(
            "--build-dir",
            str(self.build_dir),
            "--report-dir",
            str(self.report_dir),
            "--since",
            ref,
            "--threshold",
            "80",
        )

    def test_since_without_changes_says_nothing_was_tested(self) -> None:
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = self.run_since("HEAD")

        # A change that touches no source is not a failure, but it must not read like a clean run.
        self.assertEqual(exit_code, 0, stdout)
        reason = "No source line changed since HEAD, so there was nothing to mutate."
        self.assertIn(reason, stdout)
        self.assertEqual(
            (self.report_dir / "summary.md").read_text(),
            f"## mutant_strain mutation testing\n\n**Nothing was mutation tested.** {reason}\n",
        )

    def test_since_with_only_unexecuted_changes_says_nothing_was_tested(self) -> None:
        configure_project(self.root, self.build_dir)
        source = self.root / "src" / "sample.cpp"
        source.write_text("// a comment\n" + source.read_text())
        run_checked(
            "git", "-c", "user.name=s", "-c", "user.email=s@example.com", "commit", "-qam", "comment", cwd=self.root
        )

        exit_code, stdout, _ = self.run_since("HEAD~1")

        self.assertEqual(exit_code, 0, stdout)
        self.assertIn(
            "**Nothing was mutation tested.** No mutant was generated on the 1 line changed since HEAD~1: "
            "the selected tests don't execute them, or they hold nothing to mutate.",
            (self.report_dir / "summary.md").read_text(),
        )

    def test_survivors_of_weak_tests_group_into_the_patterns_that_name_the_missing_tests(self) -> None:
        (self.root / "include" / "sample.hpp").write_text(RECOGNISER_HEADER)
        (self.root / "src" / "sample.cpp").write_text(RECOGNISER_SOURCE)
        (self.root / "tests" / "sample_tests.cpp").write_text(RECOGNISER_TEST)
        (self.root / "tests" / "other_tests.cpp").write_text("int main() { return 0; }\n")
        configure_project(self.root, self.build_dir)

        exit_code, stdout, _ = run_cli(
            *("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir)),
            *("-R", "^sample_tests$", "--engine", "lexer"),
        )

        self.assertEqual(exit_code, 0, stdout)
        boundary = "4 survivors move a comparison's limit by one in sample.cpp: add a test exactly at the limit"
        and_to_or = (
            "2 survivors turn `&&` into `||` in sample.cpp: add inputs that must be rejected, "
            "since the tests check only what is accepted"
        )
        hotspot = "hotspot: is_identifier_start() in sample.cpp has 6 survivors"
        self.assertIn(f"▸ Patterns\n  · {boundary}\n  · {and_to_or}\n  · {hotspot}", stdout)
        summary = (self.report_dir / "summary.md").read_text()
        self.assertIn(f"### Patterns\n\n- {boundary}\n- {and_to_or}\n- {hotspot}", summary)
        report = json.loads((self.report_dir / "report.json").read_text())
        primary = [pattern for pattern in report["patterns"] if pattern["primary"]]
        self.assertEqual(
            [(pattern["kind"], pattern["survivors"]) for pattern in primary], [("boundary", 4), ("and-to-or", 2)]
        )
        ids = [mutant for pattern in primary for mutant in pattern["mutants"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("<h2>Patterns</h2>", (self.report_dir / "index.html").read_text())

    def use_code_evaluated_only_at_compile_time(self) -> None:
        (self.root / "include" / "sample.hpp").write_text(COMPILE_TIME_HEADER)
        (self.root / "src" / "sample.cpp").write_text(COMPILE_TIME_SOURCE)
        (self.root / "tests" / "sample_tests.cpp").write_text(COMPILE_TIME_TEST)
        (self.root / "tests" / "other_tests.cpp").write_text("int main() { return 0; }\n")
        configure_project(self.root, self.build_dir)

    def test_lines_evaluated_only_at_compile_time_are_reported_as_not_mutated(self) -> None:
        self.use_code_evaluated_only_at_compile_time()

        exit_code, stdout, _ = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout)
        self.assertEqual(self.mutant_states(), [(3, "aor", "-", "killed")])
        self.assertIn("src/sample.cpp:7: not mutated: evaluated at compile time only", stdout)
        self.assertIn("src/sample.cpp:9: not mutated: evaluated at compile time only", stdout)
        self.assertNotIn("src/sample.cpp:13: not mutated", stdout)
        self.assertIn("2 lines not mutated: evaluated at compile time only; mutate them with --compile-time", stdout)
        self.assertIn(
            "2 lines not mutated: evaluated at compile time only", (self.report_dir / "summary.md").read_text()
        )

    def test_compile_time_mutants_failing_a_static_assert_are_killed_at_compile_time(self) -> None:
        self.use_code_evaluated_only_at_compile_time()

        for strategy in ("per-test", "per-mutant"):
            with self.subTest(strategy=strategy):
                exit_code, stdout, _ = run_cli(
                    *("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir)),
                    *("-R", "^sample_tests$", "--engine", "lexer", "--compile-time", "--strategy", strategy),
                )

                self.assertEqual(exit_code, 0, stdout)
                self.assertEqual(
                    self.mutant_states(),
                    [
                        (3, "aor", "-", "killed"),
                        (7, "aor", "/", "killed_at_compile_time"),
                        (9, "aor", "+", "compile_error"),
                    ],
                )
                self.assertIn("mutation score 100.0%", stdout)
                self.assertNotIn("not mutated: evaluated at compile time only", stdout)
                self.assertEqual((self.root / "src" / "sample.cpp").read_text(), COMPILE_TIME_SOURCE)
        # The second run knows both outcomes from the build cache.
        # Clang adds the failed requirement to the message; GCC does not.
        self.assertRegex(stdout, r"static assertion failed[^\n]*, known from the cache")
        self.assertIn("rejected by -fsyntax-only, known from the cache", stdout)

    def use_a_header_that_only_a_static_assert_evaluates(self) -> None:
        (self.root / "include" / "twice.hpp").write_text(HEADER_ONLY_EVALUATED_AT_COMPILE_TIME)
        tests = self.root / "tests" / "sample_tests.cpp"
        tests.write_text('#include "twice.hpp"\n' + tests.read_text() + "static_assert(twice(3) == 6);\n")
        configure_project(self.root, self.build_dir)

    def test_a_header_that_no_test_executes_a_line_of_is_reported_as_not_mutated(self) -> None:
        self.use_a_header_that_only_a_static_assert_evaluates()

        # The strategy that says, test by test, how many files the coverage data names.
        exit_code, stdout, stderr = self.run_sample_tests("lexer", "--strategy", "per-test")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)
        self.assertIn("include/twice.hpp:4: not mutated: evaluated at compile time only", stdout)
        self.assertIn("1 line not mutated: evaluated at compile time only; mutate them with --compile-time", stdout)
        # The header is found from what the test program includes: no coverage data names it. How many lines of
        # the one file that has data count as executed differs between GCC's gcov and LLVM's.
        self.assertRegex(stdout, r"✓ coverage: \d+ executed lines in 1 project file\n")

    def test_a_header_that_no_test_executes_a_line_of_is_mutated_at_compile_time(self) -> None:
        self.use_a_header_that_only_a_static_assert_evaluates()

        for strategy in ("per-test", "per-mutant"):
            with self.subTest(strategy=strategy):
                exit_code, stdout, stderr = run_cli(
                    *("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir)),
                    *("-R", "^sample_tests$", "--engine", "lexer", "--compile-time", "--strategy", strategy),
                )

                self.assertEqual(exit_code, 0, stdout + stderr)
                report = json.loads((self.report_dir / "report.json").read_text())
                self.assertEqual(list(report["files"]), ["include/twice.hpp", "src/sample.cpp"])
                self.assertEqual(
                    [
                        (mutant["location"]["start"]["line"], mutant["replacement"], mutant["statusReason"])
                        for mutant in report["files"]["include/twice.hpp"]["mutants"]
                    ],
                    [(4, "/", "killed_at_compile_time")],
                )
                self.assertEqual(self.mutant_states(), SINGLE_TEST_STATES)
                self.assertEqual(
                    (self.root / "include" / "twice.hpp").read_text(), HEADER_ONLY_EVALUATED_AT_COMPILE_TIME
                )

    def test_the_mutant_of_a_header_says_what_it_rebuilds_and_comes_after_those_of_the_sources(self) -> None:
        (self.root / "include" / "half.hpp").write_text(HEADER_OF_TWO_TRANSLATION_UNITS)
        for name in ("src/sample.cpp", "tests/sample_tests.cpp"):
            source = self.root / name
            source.write_text('#include "half.hpp"\n' + source.read_text())
        tests = self.root / "tests" / "sample_tests.cpp"
        tests.write_text(tests.read_text().replace("  return 0;\n", "  if (half(4) != 2) { return 1; }\n  return 0;\n"))
        configure_project(self.root, self.build_dir)

        exit_code, stdout, stderr = self.run_sample_tests("lexer")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertIn("· include/half.hpp: 1 mutant on 1 line, each rebuilds 2 translation units\n", stdout)
        self.assertRegex(stdout, r"· src/sample\.cpp: \d+ mutants on \d+ lines\n")
        # By its path the header would be the first: `include/` sorts before `src/`.
        *of_sources, last = re.findall(r"(?m)^ +\[\d+/\d+\] \w+ +(\S+?):", stdout)
        self.assertEqual((set(of_sources), last), ({"src/sample.cpp"}, "include/half.hpp"))

    def test_a_source_folder_that_is_no_git_repository_is_refused_with_what_to_do(self) -> None:
        run_checked("cmake", "-S", self.root, "-B", self.build_dir, cwd=self.root)

        with mock.patch.dict("os.environ", {"GIT_CEILING_DIRECTORIES": str(self.tmp)}):
            exit_code, _, stderr = run_cli("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir))

        self.assertEqual(exit_code, 2)
        self.assertIn(f"{self.root.resolve()} is not a git repository", stderr)
        self.assertIn("Run `git init && git add -A && git commit -m baseline` there first", stderr)
        self.assertNotIn("returned non-zero exit status", stderr)

    def test_dirty_working_tree_is_refused(self) -> None:
        configure_project(self.root, self.build_dir)
        (self.root / "src" / "sample.cpp").write_text("// local edit\n")

        exit_code, _, stderr = run_cli("--build-dir", str(self.build_dir), "--report-dir", str(self.report_dir))

        self.assertEqual(exit_code, 2)
        self.assertIn("clean working tree", stderr)


C_PROJECT = {
    "CMakeLists.txt": """cmake_minimum_required(VERSION 3.14)
project(c_sample LANGUAGES C)
enable_testing()
add_library(sum sum.c)
add_executable(sum_tests sum_tests.c)
target_link_libraries(sum_tests PRIVATE sum)
add_test(NAME sum_tests COMMAND sum_tests)
""",
    "sum.h": "int sum(int lhs, int rhs);\n",
    "sum.c": '#include "sum.h"\n\nint sum(int lhs, int rhs) { return lhs + rhs; }\n',
    "sum_tests.c": '#include "sum.h"\n\nint main(void) { return sum(2, 3) == 5 ? 0 : 1; }\n',
}
# What the quick start gives a C++ project, without the macro that only the C++ standard library reads.
C_FLAGS = CXX_FLAGS.replace(" -D_GLIBCXX_ASSERTIONS", "")


@unittest.skipUnless(all(shutil.which(tool) for tool in ("cmake", "ctest", "cc", "gcov", "git")), "needs a C toolchain")
class CProjectTest(unittest.TestCase):
    """A project with no C++ in it: its flags are in CMAKE_C_FLAGS, and nothing in it uses the C++ standard library."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "project"
        self.root.mkdir()
        for name, text in C_PROJECT.items():
            (self.root / name).write_text(text)
        self.build_dir = Path(self._tmp.name) / "build"
        run_checked("git", "init", "-q", cwd=self.root)
        run_checked("git", "add", ".", cwd=self.root)
        run_checked(
            "git", "-c", "user.name=tester", "-c", "user.email=tester@example.com", "commit", "-qm", "c", cwd=self.root
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_configured_with(self, *flags: str) -> tuple[int, str, str]:
        run_checked(
            "cmake",
            "-S",
            self.root,
            "-B",
            self.build_dir,
            "-DCMAKE_BUILD_TYPE=Debug",
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
            *flags,
            cwd=self.root,
        )
        run_checked("cmake", "--build", self.build_dir, cwd=self.root)
        return run_cli(
            "--build-dir",
            str(self.build_dir),
            "--report-dir",
            str(Path(self._tmp.name) / "report"),
            "--engine",
            "lexer",
        )

    def test_the_quick_start_flags_given_to_the_c_compiler_are_all_a_c_project_needs(self) -> None:
        exit_code, stdout, stderr = self.run_configured_with(
            f"-DCMAKE_C_FLAGS={C_FLAGS}", f"-DCMAKE_EXE_LINKER_FLAGS={LINKER_FLAGS}"
        )

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertIn("stdlib_assertions", stdout.partition("safety nets that hold for the whole build: ")[2])
        # Without settings every class is mutated: the `+` and the value that `sum` returns.
        self.assertRegex(stdout, r"sum\.c +100\.0% +2 mutants  2 detected  0 survived")

    def test_a_c_project_without_coverage_is_told_to_set_the_flags_of_the_c_compiler(self) -> None:
        exit_code, _, stderr = self.run_configured_with()

        self.assertEqual(exit_code, 2)
        self.assertIn("add --coverage to CMAKE_C_FLAGS and CMAKE_EXE_LINKER_FLAGS:", stderr)
        self.assertNotIn("CMAKE_CXX_FLAGS", stderr)


# The project of the issue: all of its code is a header, and all of its tests are static_asserts.
COMPILE_TIME_PROJECT = {
    "CMakeLists.txt": """cmake_minimum_required(VERSION 3.14)
project(compile_time LANGUAGES CXX)
enable_testing()
add_library(mathlib INTERFACE)
target_include_directories(mathlib INTERFACE include)
add_executable(static_tests tests/static_tests.cpp)
target_link_libraries(static_tests PRIVATE mathlib)
add_test(NAME static_tests COMMAND static_tests)
""",
    "include/twice.hpp": HEADER_ONLY_EVALUATED_AT_COMPILE_TIME,
    "tests/static_tests.cpp": '#include "twice.hpp"\n\nstatic_assert(twice(3) == 6);\n\nint main() { return 0; }\n',
}


@unittest.skipUnless(all(shutil.which(tool) for tool in TOOLS), "needs cmake, ctest, g++, gcov and git")
class CompileTimeProjectTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "project"
        for name, text in COMPILE_TIME_PROJECT.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        self.build_dir = Path(self._tmp.name) / "build"
        configure_project(self.root, self.build_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_cli(self, *options: str) -> tuple[int, str, str]:
        report = str(Path(self._tmp.name) / "report")
        return run_cli("--build-dir", str(self.build_dir), "--report-dir", report, "--engine", "lexer", *options)

    def test_a_run_that_mutates_nothing_says_what_only_the_compiler_evaluates(self) -> None:
        exit_code, stdout, stderr = self.run_cli()

        self.assertEqual(exit_code, 2, stdout + stderr)
        self.assertIn("no mutant was generated for any test", stderr)
        self.assertIn("1 line not mutated: evaluated at compile time only; mutate them with --compile-time", stderr)

    def test_its_mutants_are_killed_at_compile_time(self) -> None:
        exit_code, stdout, stderr = self.run_cli("--compile-time")

        self.assertEqual(exit_code, 0, stdout + stderr)
        self.assertRegex(stdout, r"killed_at_compile_time +include/twice\.hpp:4:\d+ \[aor\] `\*` → `/`")
        self.assertIn("mutation score 100.0%", stdout)


if __name__ == "__main__":
    unittest.main()
