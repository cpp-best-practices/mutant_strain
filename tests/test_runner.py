import os
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest import mock

from strain.estimate import BuildTimes, Order
from strain.mutators import Mutant, Suppressions
from strain.results import MutantState, SurvivorKind
from strain.build import OtherPrograms, Target
from strain.config import Config
from strain.ctest import RunResult, Scheduling
from strain.runner import (
    CoveredMutant,
    CoveringTest,
    Outcome,
    PlannedMutant,
    Runner,
    RunOptions,
    Strategy,
    StrainError,
    batches,
    listed,
    needs_git,
    order_mutants,
    short_path,
)

MUTANT = Mutant("src/a.cpp", 3, 11, 40, "ror", "<", "<=")


class ShortPathTest(unittest.TestCase):
    def test_a_path_under_the_working_directory_is_shown_relative(self) -> None:
        self.assertEqual(short_path(Path.cwd() / "build" / "debug"), os.path.join("build", "debug"))

    def test_a_path_far_from_the_working_directory_stays_absolute(self) -> None:
        self.assertEqual(short_path(Path(Path.cwd().anchor)), str(Path(Path.cwd().anchor)))


class ListedTest(unittest.TestCase):
    def test_a_few_names_are_all_given(self) -> None:
        self.assertEqual(listed(["a.cpp"]), "a.cpp")
        self.assertEqual(listed(["a.cpp", "b.cpp", "c.cpp"]), "a.cpp, b.cpp, c.cpp")

    def test_many_names_are_counted_and_the_first_is_given(self) -> None:
        self.assertEqual(listed(["a.cpp", "b.cpp", "c.cpp", "d.cpp"]), "4 files, e.g. a.cpp")


class ResumeTest(unittest.TestCase):
    """Resuming a per-mutant run reuses what the interrupted run recorded and runs only the rest."""

    def setUp(self) -> None:
        self.recorded: dict[str, Outcome] = {}
        self.runner = object.__new__(Runner)
        self.runner.ignored_outcome = lambda planned: None  # type: ignore[method-assign]
        self.runner.previous_outcome = lambda test, mutant, events: self.recorded.get(test)  # type: ignore[method-assign]
        self.runner.run_covering_tests = mock.Mock(side_effect=self.run_tests)  # type: ignore[method-assign]
        source = mock.sentinel.source
        self.entry = CoveredMutant(
            PlannedMutant(source, Suppressions(), MUTANT),
            [CoveringTest(name, 0.1, source) for name in ("fast", "middle", "slow")],
        )

    @staticmethod
    def run_tests(entry: CoveredMutant, tests: list[CoveringTest], label: str) -> list[tuple[CoveringTest, Outcome]]:
        return [(test, Outcome(MutantState.SURVIVED, SurvivorKind.NOT_DETECTED)) for test in tests]

    def outcomes(self) -> list[tuple[str, MutantState]]:
        return [(test.name, outcome.state) for test, outcome in self.runner.covered_outcomes(self.entry, None, "")]  # type: ignore[arg-type]

    def test_tests_recorded_out_of_order_are_not_run_again(self) -> None:
        # The baselines of the interrupted run ordered the tests differently.
        self.recorded["slow"] = Outcome(MutantState.SURVIVED, SurvivorKind.NOT_DETECTED)
        self.assertEqual(
            self.outcomes(),
            [("slow", MutantState.SURVIVED), ("fast", MutantState.SURVIVED), ("middle", MutantState.SURVIVED)],
        )
        [call] = self.runner.run_covering_tests.call_args_list  # type: ignore[attr-defined]
        self.assertEqual([test.name for test in call.args[1]], ["fast", "middle"])

    def test_a_recorded_kill_runs_nothing(self) -> None:
        self.recorded["middle"] = Outcome(MutantState.KILLED)
        self.assertEqual(self.outcomes(), [("middle", MutantState.KILLED)])
        self.runner.run_covering_tests.assert_not_called()  # type: ignore[attr-defined]


class ParallelTestsTest(unittest.TestCase):
    """With --jobs N, the covering tests of a mutant run N at a time, and the run stops after the batch that kills it."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.runner.options = RunOptions(strategy=Strategy.PER_MUTANT, jobs=2)
        self.runner.build_dir = Path("build")
        self.runner.console = mock.Mock()
        self.runner.known_build_failure = lambda planned: None  # type: ignore[method-assign]
        self.runner.mutated = lambda planned: nullcontext()  # type: ignore[method-assign, assignment, return-value]
        self.runner.build_mutant = lambda planned, targets, label: None  # type: ignore[method-assign]
        self.runner.targets_for = lambda tests: [None]  # type: ignore[method-assign]
        self.runner.scheduling = {}
        source = mock.Mock()
        source.coverage.lines = {}
        self.entry = covered(MUTANT, 0.1, 0.2, 0.3, 0.4)
        self.entry.tests = [CoveringTest(test.name, test.duration, source) for test in self.entry.tests]
        self.both_running = threading.Barrier(2, timeout=5)
        self.ran: list[str] = []

    def run_test(self, build_dir: Path, name: str, timeout: float) -> RunResult:
        self.ran.append(name)
        if name in ("test0", "test1"):
            # Fails with BrokenBarrierError unless the other test of the batch runs at the same time.
            self.both_running.wait()
        returncode = 1 if name == "test3" else 0
        return RunResult(returncode=returncode, output="", duration=0.1, timed_out=False)

    def outcomes(self) -> list[tuple[str, MutantState]]:
        with mock.patch("strain.ctest.run_test", side_effect=self.run_test):
            outcomes = self.runner.run_covering_tests(self.entry, self.entry.tests, "")
        return [(test.name, outcome.state) for test, outcome in outcomes]

    def test_the_tests_of_a_batch_run_at_the_same_time_and_report_in_order(self) -> None:
        self.assertEqual(
            self.outcomes(),
            [
                ("test0", MutantState.SURVIVED),
                ("test1", MutantState.SURVIVED),
                ("test2", MutantState.SURVIVED),
                ("test3", MutantState.KILLED),
            ],
        )

    def test_no_batch_starts_after_the_one_that_kills_the_mutant(self) -> None:
        self.entry.tests = [self.entry.tests[2], self.entry.tests[3], *self.entry.tests[:2]]
        self.assertEqual(self.outcomes(), [("test2", MutantState.SURVIVED), ("test3", MutantState.KILLED)])
        self.assertEqual(sorted(self.ran), ["test2", "test3"])

    def test_tests_that_share_a_resource_lock_run_one_after_the_other(self) -> None:
        # test0 and test1 wait for each other when they run together; apart, the wait fails within its 5 seconds.
        self.both_running = threading.Barrier(2, timeout=0.2)
        shared = Scheduling(locks=frozenset({"shared_file"}))
        self.runner.scheduling = {"test0": shared, "test1": shared}
        with self.assertRaises(threading.BrokenBarrierError):
            self.outcomes()
        self.assertEqual(self.ran, ["test0"])

    def test_jobs_needs_the_per_mutant_strategy(self) -> None:
        self.runner.options = RunOptions(strategy=Strategy.PER_TEST, jobs=2)
        with self.assertRaisesRegex(StrainError, "--strategy per-mutant"):
            self.runner.check_jobs()


def covered(mutant: Mutant, *durations: float) -> CoveredMutant:
    source = mock.sentinel.source
    return CoveredMutant(
        PlannedMutant(source, Suppressions(), mutant),
        [CoveringTest(f"test{number}", duration, source) for number, duration in enumerate(durations)],
    )


def program(name: str, *dependencies: str) -> Target:
    return Target(name, frozenset(), Path("/build/CMakeFiles") / f"{name}.dir", frozenset(dependencies), is_linked=True)


class OtherProgramsOfATestTest(unittest.TestCase):
    """A test that starts another program has that program rebuilt with each of its mutants."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        targets = [program("driver"), program("helper"), program("unit_tests", "plugin"), program("plugin")]
        self.runner.test_targets = {"drives_helper": targets[0], "unit": targets[2]}
        self.runner.other_programs = OtherPrograms({target.name: target for target in targets})
        self.runner.verify_coverage_data = mock.Mock()  # type: ignore[method-assign]
        self.coverage = mock.Mock()
        self.coverage.collect.return_value = mock.sentinel.coverage
        self.runner.coverage = self.coverage

    def ran(self, test: str, *data_files: str) -> None:
        self.coverage.data_files.return_value = [Path("/build/CMakeFiles") / name for name in data_files]
        self.assertIs(self.runner.coverage_of(test), mock.sentinel.coverage)

    def test_the_targets_of_a_test_are_its_own_and_the_programs_it_ran(self) -> None:
        self.ran("drives_helper", "driver.dir/driver.cpp.gcda", "helper.dir/helper.cpp.gcda")

        self.assertEqual(self.runner.targets_for(["drives_helper"]), ["driver", "helper"])

    def test_a_library_that_the_tests_own_target_is_built_from_is_not_named_again(self) -> None:
        self.ran("unit", "unit_tests.dir/unit.cpp.gcda", "plugin.dir/plugin.cpp.gcda")

        self.assertEqual(self.runner.targets_for(["unit"]), ["unit_tests"])

    def test_a_target_that_several_tests_need_is_built_once(self) -> None:
        self.runner.test_targets["drives_again"] = program("driver")
        for test in ("drives_helper", "drives_again"):
            self.ran(test, "driver.dir/driver.cpp.gcda", "helper.dir/helper.cpp.gcda")

        self.assertEqual(self.runner.targets_for(["drives_helper", "drives_again"]), ["driver", "helper"])

    def test_everything_is_rebuilt_when_the_target_of_a_test_is_not_known(self) -> None:
        self.ran("unit", "unit_tests.dir/unit.cpp.gcda")
        self.ran("a_script", "helper.dir/helper.cpp.gcda")

        self.assertEqual(self.runner.targets_for(["unit", "a_script"]), [None])

    def test_the_coverage_data_is_checked_for_the_test_that_wrote_it(self) -> None:
        self.ran("unit", "unit_tests.dir/unit.cpp.gcda")

        self.runner.verify_coverage_data.assert_called_once_with("unit", mock.sentinel.coverage)  # type: ignore[attr-defined]


class TestCodeTest(unittest.TestCase):
    """The code of a test is what the program it runs is built from, unless the configuration says otherwise."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.runner.source_dir = Path("/project")
        self.runner.build_dir = Path("/build")
        self.runner.config = Config(not_test_code=("app/*",))
        self.runner.test_headers = frozenset({Path("/project/tests/checks.hpp"), Path("/project/app/shared.hpp")})
        sources = ("/project/tests/unit.cpp", "/project/app/main.cpp", "/build/generated.cpp", "/elsewhere/glue.cpp")
        self.runner.test_targets = {"unit": Target("unit", frozenset(Path(source) for source in sources))}

    def test_the_sources_of_its_program_and_the_headers_of_the_test_programs(self) -> None:
        self.assertEqual(
            self.runner.test_code("unit"),
            # A source that the build generated, or one from outside the project, has no name a pattern could match.
            frozenset(
                Path(file)
                for file in (
                    "/project/tests/unit.cpp",
                    "/project/tests/checks.hpp",
                    "/build/generated.cpp",
                    "/elsewhere/glue.cpp",
                )
            ),
        )

    def test_a_test_that_runs_no_program_of_the_build_has_none(self) -> None:
        self.assertEqual(self.runner.test_code("script"), frozenset())


CONSTEXPR_HEADER = "constexpr int twice(int value) { return value * 2; }\n"
# A project and what is around it: only the first two files are the project's own code to mutate.
FILES_OF_A_BUILD = {
    "project/include/twice.hpp": CONSTEXPR_HEADER,
    "project/library/used_by_the_library.hpp": CONSTEXPR_HEADER,
    "project/include/declarations.hpp": "int add(int lhs, int rhs);\n",
    "project/include/covered.hpp": CONSTEXPR_HEADER,
    "project/third_party/vendored.hpp": CONSTEXPR_HEADER,
    "project/tools/unrelated.hpp": CONSTEXPR_HEADER,
    "project/build/generated.hpp": CONSTEXPR_HEADER,
    "outside/system.hpp": CONSTEXPR_HEADER,
}


class FilesOnlyTheCompilerEvaluatesTest(unittest.TestCase):
    """Files with `constexpr` functions that a test program is compiled from, though it runs no line of them."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name).resolve()
        self.files = {name: self.write(root / name, text) for name, text in FILES_OF_A_BUILD.items()}
        self.runner = object.__new__(Runner)
        self.runner.source_dir = root / "project"
        self.runner.build_dir = root / "project" / "build"
        self.runner.config = Config(exclude=("third_party/*",))
        self.runner.compile_time_files = {}
        targets = [program("unit", "library"), program("library"), program("tool")]
        self.runner.test_targets = {"unit": targets[0]}
        self.runner.other_programs = OtherPrograms({target.name: target for target in targets})
        # The test program is built from the library; the tool is another program, which the test does not run.
        elsewhere = {"library": "project/library/used_by_the_library.hpp", "tool": "project/tools/unrelated.hpp"}
        self.runner.compiled_files = {name: frozenset({self.files[file]}) for name, file in elsewhere.items()}
        self.runner.compiled_files["unit"] = frozenset(
            set(self.files.values()) - {self.files[file] for file in elsewhere.values()}
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    @staticmethod
    def write(path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def found(self, test: str = "unit") -> list[str]:
        known = {self.files["project/include/covered.hpp"]}
        return [source.relative for source in self.runner.files_only_the_compiler_evaluates(test, known)]

    def test_project_files_with_constexpr_functions_of_the_program_and_of_what_it_is_built_from(self) -> None:
        # Not a file without such a function, one that is already known, one that the configuration excludes, one
        # from the build folder or from outside the project, or one of a program the test does not run.
        self.assertEqual(self.found(), ["include/twice.hpp", "library/used_by_the_library.hpp"])

    def test_such_a_file_has_its_text_and_no_coverage(self) -> None:
        (source,) = self.runner.files_only_the_compiler_evaluates(
            "unit", set(self.files.values()) - {self.files["project/include/twice.hpp"]}
        )

        self.assertEqual((source.path, source.text), (self.files["project/include/twice.hpp"], CONSTEXPR_HEADER))
        self.assertEqual(source.coverage.executed_lines(), set())

    def test_a_file_is_read_once_for_all_the_tests(self) -> None:
        first = self.runner.files_only_the_compiler_evaluates("unit", ())
        self.files["project/include/twice.hpp"].unlink()

        self.assertEqual(self.runner.files_only_the_compiler_evaluates("unit", ()), first)

    def test_a_file_that_is_gone_is_none(self) -> None:
        self.files["project/include/twice.hpp"].unlink()

        self.assertEqual(self.found(), ["library/used_by_the_library.hpp"])

    def test_a_test_that_runs_no_program_of_the_build_has_none(self) -> None:
        self.assertEqual(self.found("script"), [])

    def test_a_build_that_recorded_nothing_has_none(self) -> None:
        self.runner.compiled_files = {}

        self.assertEqual(self.found(), [])


class NeedsGitTest(unittest.TestCase):
    def test_a_problem_with_a_remedy_names_the_command_to_run(self) -> None:
        self.assertTrue(needs_git("no commit yet", "git commit").endswith(". Run `git commit` there first"))

    def test_a_problem_without_a_remedy_names_no_command(self) -> None:
        message = needs_git("git is not on PATH", "")
        self.assertTrue(message.startswith("git is not on PATH; "))
        self.assertNotIn("Run `", message)


class BatchesTest(unittest.TestCase):
    """The tests of a mutant, in order, in groups that CTest itself would run side by side."""

    def names(self, size: int, **scheduling: Scheduling) -> list[list[str]]:
        tests = [CoveringTest(name, 0.1, mock.Mock()) for name in ("a", "b", "c", "d")]
        return [[test.name for test in batch] for batch in batches(tests, size, scheduling)]

    def test_as_many_at_a_time_as_there_are_jobs(self) -> None:
        self.assertEqual(self.names(2), [["a", "b"], ["c", "d"]])
        self.assertEqual(self.names(3), [["a", "b", "c"], ["d"]])
        self.assertEqual(self.names(1), [["a"], ["b"], ["c"], ["d"]])

    def test_tests_that_share_a_lock_go_into_different_batches(self) -> None:
        shared = Scheduling(locks=frozenset({"port 8080"}))
        self.assertEqual(self.names(4, b=shared, c=shared), [["a", "b"], ["c", "d"]])

    def test_a_serial_test_is_a_batch_of_its_own(self) -> None:
        self.assertEqual(self.names(4, b=Scheduling(alone=True)), [["a"], ["b"], ["c", "d"]])

    def test_a_batch_holds_no_more_processors_than_there_are_jobs(self) -> None:
        self.assertEqual(self.names(4, b=Scheduling(processors=3)), [["a", "b"], ["c", "d"]])
        self.assertEqual(self.names(4, a=Scheduling(processors=3)), [["a", "b"], ["c", "d"]])

    def test_a_test_that_needs_more_processors_than_there_are_jobs_still_runs_alone(self) -> None:
        self.assertEqual(self.names(2, b=Scheduling(processors=8)), [["a"], ["b"], ["c", "d"]])


class OrderTest(unittest.TestCase):
    """The cheapest mutants run first, so most results arrive early; --order source keeps file and offset order."""

    def setUp(self) -> None:
        self.central = covered(Mutant("src/a.cpp", 1, 5, 4, "aor", "+", "-"), 0.5, 2.0, 9.0)
        self.leaf = covered(Mutant("src/a.cpp", 9, 5, 90, "ror", "<", "<="), 0.5)
        self.other = covered(Mutant("src/b.cpp", 2, 5, 10, "lcr", "&&", "||"), 1.0)
        self.planned = [self.central, self.leaf, self.other]

    def test_cost_order_runs_the_mutants_with_the_cheapest_covering_tests_first(self) -> None:
        ordered = order_mutants(self.planned, Order.COST, BuildTimes())
        self.assertEqual(ordered, [self.leaf, self.other, self.central])

    def test_cost_order_counts_what_building_each_file_took(self) -> None:
        builds = BuildTimes()
        builds.observe("src/a.cpp", 5.0)
        builds.observe("src/b.cpp", 1.0)
        ordered = order_mutants(self.planned, Order.COST, builds)
        self.assertEqual(ordered, [self.other, self.leaf, self.central])

    def test_source_order_keeps_file_and_offset_order(self) -> None:
        ordered = order_mutants([self.other, self.leaf, self.central], Order.SOURCE, BuildTimes())
        self.assertEqual(ordered, [self.central, self.leaf, self.other])


if __name__ == "__main__":
    unittest.main()
