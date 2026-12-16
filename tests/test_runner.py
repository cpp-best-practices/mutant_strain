import io
import os
import tempfile
import threading
import unittest
from collections import Counter
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from unittest import mock

from mutant_strain.estimate import BuildTimes, Order
from mutant_strain.mutators import Engine, Mutant, Suppressions
from mutant_strain.operator_sites import EngineError, Preprocessing
from mutant_strain.results import CombinedResult, MutantResult, MutantState, SurvivorKind
from mutant_strain.build import (
    BuildClock,
    CompilationDatabase,
    CompileCommand,
    OtherPrograms,
    Target,
    generator_warning,
    nanoseconds,
    whole_seconds,
)
from mutant_strain.config import CONFIG_FILE, Config
from mutant_strain.console import BOLD, DIM, GREEN, RED, RESET, YELLOW, Console, UiMode
from mutant_strain.coverage import FileCoverage, LineCoverage
from mutant_strain.ctest import RunResult, Scheduling
from mutant_strain.safety_nets import Level, RelaxedSafetyNet, SafetyNet
from mutant_strain.safety_nets import describe as describe_safety_net
from mutant_strain.runner import (
    BaselinedTest,
    CoveredMutant,
    CoveringTest,
    Outcome,
    PlannedMutant,
    Runner,
    RunOptions,
    SourceFile,
    Strategy,
    RunError,
    batches,
    cmake_source_dir,
    listed,
    needs_git,
    order_mutants,
    short_path,
    survivor_kind,
)

MUTANT = Mutant("src/a.cpp", 3, 11, 40, "ror", "<", "<=")


class CmakeSourceDirTest(unittest.TestCase):
    """Where the sources are, as the build folder's cache says, and what is wrong with a folder that does not say."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.build_dir = Path(folder.name).resolve() / "build"
        self.build_dir.mkdir()

    def test_the_cache_names_the_source_folder_which_is_made_absolute_and_plain(self) -> None:
        (self.build_dir / "CMakeCache.txt").write_text(
            f"# This is the CMakeCache file.\nCMAKE_HOME_DIRECTORY:INTERNAL={self.build_dir}/../project\n"
        )
        self.assertEqual(cmake_source_dir(self.build_dir), self.build_dir.parent / "project")

    def test_a_folder_without_a_cache_is_not_a_build_folder(self) -> None:
        with self.assertRaises(RunError) as refused:
            cmake_source_dir(self.build_dir)
        self.assertEqual(str(refused.exception), f"{self.build_dir} is not a CMake build directory (no CMakeCache.txt)")

    def test_a_cache_that_does_not_name_the_sources_is_named_itself(self) -> None:
        (self.build_dir / "CMakeCache.txt").write_text("CMAKE_BUILD_TYPE:STRING=Debug\n")
        with self.assertRaises(RunError) as refused:
            cmake_source_dir(self.build_dir)
        self.assertEqual(
            str(refused.exception), f"{self.build_dir / 'CMakeCache.txt'} does not name a source directory"
        )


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
        self.runner.targets_for = lambda tests: []  # type: ignore[method-assign]
        self.runner.scheduling = {}
        self.runner.mutant_tests_run = 0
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
        with mock.patch("mutant_strain.ctest.run_test", side_effect=self.run_test):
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

    def test_jobs_cannot_be_combined_with_the_per_test_strategy(self) -> None:
        self.runner.options = RunOptions(strategy=Strategy.PER_TEST, jobs=2)
        with self.assertRaises(RunError) as refused:
            self.runner.check_jobs()
        self.assertEqual(
            str(refused.exception),
            "--jobs 2 runs the covering tests of a mutant together, and --strategy per-test gives each test a build of "
            "its own; leave one of them out",
        )

    def test_jobs_is_announced_under_the_default_strategy(self) -> None:
        self.runner.options = RunOptions(jobs=3)
        self.runner.console = mock.Mock()
        self.runner.check_jobs()
        self.runner.console.step.assert_called_once_with(
            "--jobs 3: up to 3 covering tests of each mutant run at a time"
        )

    def test_one_job_is_not_announced_under_either_strategy(self) -> None:
        for strategy in Strategy:
            with self.subTest(strategy=strategy):
                self.runner.options = RunOptions(strategy=strategy)
                self.runner.console = mock.Mock()
                self.runner.check_jobs()
                self.runner.console.step.assert_not_called()


class EvaluateCoveredTest(unittest.TestCase):
    """What the per-mutant strategy records and shows of a mutant: one result for each test that ran on it."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.spared = Counter()
        self.record = self.runner.record = mock.Mock()  # type: ignore[method-assign]
        self.runner.finish_estimate = mock.Mock()  # type: ignore[method-assign]
        self.show_mutant = self.runner.show_mutant = mock.Mock()  # type: ignore[method-assign]
        self.source = mock.Mock()
        self.source.text = "the source"
        self.source.coverage.lines = {MUTANT.line: mock.sentinel.line_coverage}
        self.source.coverage.function_at.return_value = "less(int, int)"
        tests = [CoveringTest("fast", 0.1, self.source), CoveringTest("slow", 0.2, self.source)]
        self.entry = CoveredMutant(PlannedMutant(self.source, Suppressions(), MUTANT), tests)

    def ran_on_the_fast_test(self, outcome: Outcome) -> None:
        self.covered_outcomes = mock.Mock(return_value=[(self.entry.tests[0], outcome)])
        self.runner.covered_outcomes = self.covered_outcomes  # type: ignore[method-assign]

    def test_a_result_has_the_kind_of_survivor_and_the_function_and_goes_to_the_log_and_the_console(self) -> None:
        self.ran_on_the_fast_test(Outcome(MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, "survived"))

        results = self.runner.evaluate_covered(0, self.entry, mock.sentinel.events, "[1/2]")

        result = MutantResult(MUTANT, "fast", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, "less(int, int)")
        self.assertEqual(results, [result])
        self.source.coverage.function_at.assert_called_once_with(MUTANT.line)
        self.record.assert_called_once_with(result, mock.sentinel.events)
        self.console.mutant_evaluated.assert_called_once_with(result, "the source", mock.sentinel.line_coverage)
        self.show_mutant.assert_called_once_with("[1/2]", MUTANT, MutantState.SURVIVED, "fast: survived")

    def test_a_result_names_the_assertion_macro_whose_call_the_mutant_lies_in(self) -> None:
        in_an_assertion = Suppressions(assertions=((MUTANT.offset, MUTANT.offset + 1, "MY_ASSERT"),))
        self.entry = CoveredMutant(PlannedMutant(self.source, in_an_assertion, MUTANT), self.entry.tests)
        self.ran_on_the_fast_test(Outcome(MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, "survived"))

        [result] = self.runner.evaluate_covered(0, self.entry, mock.sentinel.events, "[1/2]")

        self.assertEqual(result.assertion, "MY_ASSERT")

    def test_the_build_and_the_tests_of_the_mutant_are_shown_under_its_place_in_the_run(self) -> None:
        self.ran_on_the_fast_test(Outcome(MutantState.KILLED, None, "killed"))
        self.runner.evaluate_covered(0, self.entry, mock.sentinel.events, "[1/2]")
        self.covered_outcomes.assert_called_once_with(
            self.entry, mock.sentinel.events, "  [1/2] src/a.cpp:3:11 [ror] `<` → `<=`"
        )

    def test_each_mutant_a_test_was_not_given_is_counted_for_that_test_and_told_to_the_console(self) -> None:
        self.ran_on_the_fast_test(Outcome(MutantState.KILLED, None, "killed"))
        self.runner.evaluate_covered(0, self.entry, mock.sentinel.events, "[1/2]")
        self.runner.evaluate_covered(1, self.entry, mock.sentinel.events, "[2/2]")
        self.assertEqual(self.runner.spared, {"slow": 2})
        self.assertEqual(self.console.mutant_spared.call_args_list, [mock.call(["slow"])] * 2)


class RunMutantsTest(unittest.TestCase):
    """The per-mutant strategy: what it plans, what it tells the estimate, and each mutant in its place."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.baselined = [BaselinedTest("unit", 0.5, []), BaselinedTest("slow", 2.0, [])]
        self.baseline_tests = self.runner.baseline_tests = mock.Mock(return_value=self.baselined)  # type: ignore[method-assign]
        self.steps = mock.Mock()
        for step in ("plan_covered_mutants", "start_estimate", "start_mutant", "rebuild_if_mutated"):
            setattr(self.runner, step, getattr(self.steps, step))
        self.summaries = self.runner.show_test_summaries = mock.Mock()  # type: ignore[method-assign]

    def run_mutants(self, covered_mutants: list[CoveredMutant]) -> list[MutantResult]:
        self.cover_mutants = self.runner.cover_mutants = mock.Mock(return_value=covered_mutants)  # type: ignore[method-assign]
        results = [
            MutantResult(entry.planned.mutant, "unit", state, None, "less(int, int)")
            for entry, state in zip(covered_mutants, [MutantState.KILLED, MutantState.TIMEOUT] * len(covered_mutants))
        ]
        self.evaluate_covered = self.runner.evaluate_covered = mock.Mock(  # type: ignore[method-assign]
            side_effect=lambda index, entry, events, progress: [results[index]]
        )
        self.runner.run_mutants(["unit", "slow"], mock.sentinel.events)
        return results

    def entry(self, mutant: Mutant, *durations: float, units: int = 1) -> CoveredMutant:
        source = mock.Mock(text=f"the source of {mutant.file}")
        tests = [CoveringTest(f"test{number}", duration, source) for number, duration in enumerate(durations)]
        return CoveredMutant(PlannedMutant(source, Suppressions(), mutant), tests, units)

    def test_the_mutants_that_the_baselined_tests_cover_are_planned_and_the_estimate_starts_with_them(self) -> None:
        in_header = replace(MUTANT, file="include/a.hpp")
        covered_mutants = [self.entry(MUTANT, 0.5, 2.0), self.entry(in_header, 2.0, units=7)]

        self.run_mutants(covered_mutants)

        self.baseline_tests.assert_called_once_with(["unit", "slow"], mock.sentinel.events)
        self.cover_mutants.assert_called_once_with(self.baselined)
        self.assertEqual(
            self.steps.mock_calls[:3],
            [
                mock.call.plan_covered_mutants(covered_mutants),
                mock.call.start_estimate([[0.5, 2.0], [2.0]], ["src/a.cpp", "include/a.hpp"], [1, 7]),
                mock.call.start_mutant(0, "the source of src/a.cpp", MUTANT),
            ],
        )

    def test_each_mutant_is_started_evaluated_and_finished_under_its_place_and_then_the_sources_are_rebuilt(
        self,
    ) -> None:
        in_header = replace(MUTANT, file="include/a.hpp")
        covered_mutants = [self.entry(MUTANT, 0.5), self.entry(in_header, 2.0)]

        results = self.run_mutants(covered_mutants)

        self.assertEqual(
            self.evaluate_covered.call_args_list,
            [
                mock.call(0, covered_mutants[0], mock.sentinel.events, "[1/2]"),
                mock.call(1, covered_mutants[1], mock.sentinel.events, "[2/2]"),
            ],
        )
        self.assertEqual(
            self.steps.mock_calls[2:],
            [
                mock.call.start_mutant(0, "the source of src/a.cpp", MUTANT),
                mock.call.start_mutant(1, "the source of include/a.hpp", in_header),
                mock.call.rebuild_if_mutated(),
            ],
        )
        self.assertEqual(
            self.console.mutant_finished.call_args_list,
            [mock.call(0, MutantState.KILLED), mock.call(1, MutantState.TIMEOUT)],
        )
        self.summaries.assert_called_once_with(["unit", "slow"], results)

    def test_the_place_of_a_mutant_is_as_wide_as_that_of_the_last(self) -> None:
        self.run_mutants([self.entry(replace(MUTANT, line=line), 0.5) for line in range(1, 11)])
        places = [call.args[3] for call in self.evaluate_covered.call_args_list]
        self.assertEqual((places[0], places[-1]), ("[ 1/10]", "[10/10]"))


class EstimateTest(unittest.TestCase):
    """What the runner tells the estimate of the time that is left."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.runner.build_times = BuildTimes(jobs=2)

    def test_the_time_of_a_build_is_kept_for_its_file_with_its_translation_units_and_for_the_mutant(self) -> None:
        self.runner.mutant_build_seconds = 1.0
        self.runner.observe_build("include/a.hpp", 8.0, 3)
        self.runner.observe_build("src/b.cpp", 1.0, 1)
        # Three translation units, two at a time, are a load of two: a load of one takes 4s.
        self.assertEqual(self.runner.build_times.estimate("include/a.hpp", 1), 4.0)
        self.assertEqual(self.runner.build_times.estimate("src/b.cpp", 1), 1.0)
        self.assertEqual(self.runner.mutant_build_seconds, 10.0)

    def test_an_estimate_starts_with_the_tests_the_files_and_the_translation_units_of_the_mutants(self) -> None:
        self.runner.start_estimate([[0.5], [0.5, 2.0]], ["src/a.cpp", "include/a.hpp"], [1, 3])
        eta = self.runner.eta
        assert eta is not None
        self.assertEqual(eta.tests, [(0.5,), (0.5, 2.0)])
        self.assertEqual((eta.files, eta.loads), (["src/a.cpp", "include/a.hpp"], [1, 2]))
        self.assertIs(eta.build_times, self.runner.build_times)

    def test_a_mutant_starts_with_no_build_and_no_test_and_the_console_is_told(self) -> None:
        console = self.runner.console = mock.Mock()
        self.runner.mutant_build_seconds, self.runner.mutant_tests_run = 3.0, 2
        with mock.patch("mutant_strain.runner.time.monotonic", return_value=100.0):
            self.runner.start_mutant(4, "the source", MUTANT)
        self.assertEqual(
            (self.runner.mutant_started_at, self.runner.mutant_build_seconds, self.runner.mutant_tests_run),
            (100.0, 0.0, 0),
        )
        console.mutant_started.assert_called_once_with(4, "the source", MUTANT)

    def test_a_finished_mutant_tells_the_estimate_its_time_its_build_and_its_tests_and_the_console_what_is_left(
        self,
    ) -> None:
        console = self.runner.console = mock.Mock()
        eta = self.runner.eta = mock.Mock()
        eta.remaining.return_value = 42.0
        self.runner.mutant_started_at, self.runner.mutant_build_seconds = 100.0, 2.0
        self.runner.mutant_tests_run = 3
        with mock.patch("mutant_strain.runner.time.monotonic", return_value=107.5):
            self.runner.finish_estimate(4)
        eta.finish.assert_called_once_with(4, 7.5, 2.0, 3)
        console.eta_estimated.assert_called_once_with(42.0)

    def test_without_an_estimate_a_finished_mutant_tells_nothing(self) -> None:
        console = self.runner.console = mock.Mock()
        self.runner.eta = None
        self.runner.finish_estimate(4)
        console.eta_estimated.assert_not_called()


class RecordTest(unittest.TestCase):
    """What a run keeps of a result, in its own list and in the log of its events."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.runner.results, self.runner.killed = [], set()
        self.runner.remaining_estimate = lambda: 42.0  # type: ignore[method-assign]
        self.events = mock.Mock()

    def test_the_event_of_a_mutant_says_what_it_is_how_it_ended_and_which_assertion_it_lies_in(self) -> None:
        survived = (MutantState.SURVIVED, SurvivorKind.NOT_DETECTED)
        result = MutantResult(MUTANT, "unit", *survived, function="less(int, int)", assertion="MY_ASSERT")
        self.runner.record(result, self.events)
        self.events.emit.assert_called_once_with(
            "mutant",
            test="unit",
            id=MUTANT.id,
            file="src/a.cpp",
            line=3,
            column=11,
            operator="ror",
            original="<",
            replacement="<=",
            state=MutantState.SURVIVED,
            survivor=SurvivorKind.NOT_DETECTED,
            assertion="MY_ASSERT",
            eta=42.0,
        )
        self.assertEqual(self.runner.results, [result])
        self.assertEqual(self.runner.killed, set())

    def test_a_detected_mutant_is_kept_as_killed(self) -> None:
        self.runner.record(MutantResult(MUTANT, "unit", MutantState.TIMEOUT), self.events)
        self.assertEqual(self.runner.killed, {MUTANT.id})
        self.assertIsNone(self.events.emit.call_args.kwargs["assertion"])


class SurvivorKindTest(unittest.TestCase):
    """What a survivor needs, from the branches of its line and the decisions that the code has there."""

    def kind(self, line: LineCoverage | None, decisions: int) -> SurvivorKind | None:
        return survivor_kind(FileCoverage({} if line is None else {7: line}), 7, decisions)

    def test_a_line_without_coverage_or_without_branches_says_nothing(self) -> None:
        self.assertIsNone(self.kind(None, 1))
        self.assertIsNone(self.kind(LineCoverage(3, 0, 0), 1))

    def test_the_coverage_of_another_line_says_nothing_of_this_one(self) -> None:
        self.assertIsNone(survivor_kind(FileCoverage({8: LineCoverage(3, 2, 1)}), 7, 1))

    def test_a_decision_that_the_tests_took_one_way_needs_another_input(self) -> None:
        self.assertIs(self.kind(LineCoverage(3, 2, 1, both_ways=0), 1), SurvivorKind.NOT_REACHED)

    def test_a_line_whose_branches_were_all_taken_needs_a_stronger_assertion(self) -> None:
        self.assertIs(self.kind(LineCoverage(3, 2, 2, both_ways=1), 1), SurvivorKind.NOT_DETECTED)
        # The compiler made one branch of two decisions.
        self.assertIs(self.kind(LineCoverage(3, 2, 2, both_ways=1), 2), SurvivorKind.NOT_DETECTED)

    def test_a_branch_that_no_test_takes_on_a_line_without_a_decision_is_the_check_of_a_sanitizer(self) -> None:
        self.assertIs(self.kind(LineCoverage(3, 2, 1, both_ways=0), 0), SurvivorKind.NOT_DETECTED)

    def test_with_each_decision_taken_both_ways_the_branches_left_are_checks_of_a_sanitizer(self) -> None:
        self.assertIs(self.kind(LineCoverage(3, 6, 4, both_ways=1), 1), SurvivorKind.NOT_DETECTED)
        self.assertIs(self.kind(LineCoverage(3, 8, 6, both_ways=2), 2), SurvivorKind.NOT_DETECTED)

    def test_one_of_two_decisions_taken_one_way_needs_another_input(self) -> None:
        self.assertIs(self.kind(LineCoverage(3, 8, 5, both_ways=1), 2), SurvivorKind.NOT_REACHED)


class ClassifyTest(unittest.TestCase):
    """What the run of a test on a mutant comes to: its state, what a survivor needs, and what the user reads."""

    PASSED = RunResult(returncode=0, output="", duration=0.5, timed_out=False)
    FAILED = RunResult(returncode=8, output="", duration=0.25, timed_out=False)
    ONE_WAY = FileCoverage({MUTANT.line: LineCoverage(3, 2, 1)})

    def planned(self, decisions: dict[int, int]) -> PlannedMutant:
        return PlannedMutant(mock.Mock(), Suppressions(decisions=decisions), MUTANT)

    def test_a_survivor_on_a_line_with_a_decision_taken_one_way_was_not_reached(self) -> None:
        outcome = Runner.classify(self.PASSED, self.ONE_WAY, self.planned({MUTANT.line: 1}))
        self.assertEqual(outcome, Outcome(MutantState.SURVIVED, SurvivorKind.NOT_REACHED, "0.50s, not_reached"))

    def test_the_decisions_are_those_of_the_line_of_the_mutant(self) -> None:
        outcome = Runner.classify(self.PASSED, self.ONE_WAY, self.planned({MUTANT.line + 1: 1}))
        self.assertEqual(outcome, Outcome(MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, "0.50s, not_detected"))

    def test_the_branches_are_those_of_the_line_of_the_mutant(self) -> None:
        elsewhere = FileCoverage({MUTANT.line + 1: LineCoverage(3, 2, 1)})
        outcome = Runner.classify(self.PASSED, elsewhere, self.planned({MUTANT.line: 1}))
        self.assertEqual(outcome, Outcome(MutantState.SURVIVED, None, "0.50s"))

    def test_a_mutant_that_a_test_detects_is_no_survivor_of_any_kind(self) -> None:
        outcome = Runner.classify(self.FAILED, self.ONE_WAY, self.planned({MUTANT.line: 1}))
        self.assertEqual(outcome, Outcome(MutantState.KILLED, None, "0.25s"))


class EvaluateTest(unittest.TestCase):
    """What one test says of one mutant in the per-test strategy: the mutant is put in place, built, and run."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.planned = PlannedMutant(mock.Mock(), Suppressions(), MUTANT)
        self.known = self.runner.known_build_failure = mock.Mock(return_value=None)  # type: ignore[method-assign]
        self.mutated = self.runner.mutated = mock.MagicMock()  # type: ignore[method-assign]
        self.targets_for = self.runner.targets_for = mock.Mock(return_value=["unit_tests"])  # type: ignore[method-assign]
        self.build_mutant = self.runner.build_mutant = mock.Mock(return_value=None)  # type: ignore[method-assign]
        self.run_mutated = self.runner.run_mutated = mock.Mock(return_value=mock.sentinel.outcome)  # type: ignore[method-assign]

    def evaluate(self) -> Outcome:
        return self.runner.evaluate("unit", self.planned, 10.0, "the label")

    def test_a_mutant_that_builds_is_run_on_the_test_with_its_timeout(self) -> None:
        self.assertIs(self.evaluate(), mock.sentinel.outcome)
        self.known.assert_called_once_with(self.planned)
        self.mutated.assert_called_once_with(self.planned)
        self.targets_for.assert_called_once_with(["unit"])
        self.build_mutant.assert_called_once_with(self.planned, ["unit_tests"], "the label")
        self.run_mutated.assert_called_once_with("unit", 10.0, self.planned, "the label")

    def test_the_mutant_is_in_place_while_it_is_built_and_run_and_no_longer(self) -> None:
        steps: list[str] = []
        self.mutated.return_value.__enter__.side_effect = lambda *_: steps.append("in place")
        self.mutated.return_value.__exit__.side_effect = lambda *_: steps.append("restored")
        self.build_mutant.side_effect = lambda *_: steps.append("built")
        self.run_mutated.side_effect = lambda *_: steps.append("run")
        self.evaluate()
        self.assertEqual(steps, ["in place", "built", "run", "restored"])

    def test_a_mutant_that_does_not_build_is_not_run(self) -> None:
        self.build_mutant.return_value = mock.sentinel.problem
        self.assertIs(self.evaluate(), mock.sentinel.problem)
        self.run_mutated.assert_not_called()

    def test_a_mutant_known_to_break_the_build_is_neither_put_in_place_nor_built_nor_run(self) -> None:
        self.known.return_value = mock.sentinel.known
        self.assertIs(self.evaluate(), mock.sentinel.known)
        for step in (self.mutated, self.build_mutant, self.run_mutated):
            step.assert_not_called()


class RunTheTestsOfAMutantTest(unittest.TestCase):
    """The tests that run on a built mutant, each counted for the estimate."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.build_dir = Path("/build")
        self.runner.options = RunOptions(jobs=1)
        self.source = mock.Mock()
        self.source.coverage = mock.sentinel.coverage
        self.planned = PlannedMutant(self.source, Suppressions(), MUTANT)
        self.tests = [CoveringTest(name, 0.5, self.source) for name in ("quick", "middle", "slow")]
        self.survived = Outcome(MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, "0.50s, not_detected")
        self.killed = Outcome(MutantState.KILLED, None, "0.50s")
        self.runner.mutant_tests_run = 0

    def run_until_detected(self, *outcomes: Outcome) -> list[tuple[CoveringTest, Outcome]]:
        runs = [mock.Mock(name=f"run {number}") for number, _ in enumerate(outcomes)]
        self.run_batch = self.runner.run_batch = mock.Mock(side_effect=[[run] for run in runs])  # type: ignore[method-assign]
        self.classify = self.runner.classify = mock.Mock(side_effect=outcomes)  # type: ignore[method-assign]
        found = self.runner.run_until_detected(self.planned, self.tests, "the label")
        self.assertEqual(
            self.classify.call_args_list,
            [mock.call(run, mock.sentinel.coverage, self.planned) for run in runs[: len(found)]],
        )
        return found

    def test_the_tests_run_in_their_order_until_one_detects_the_mutant(self) -> None:
        found = self.run_until_detected(self.survived, self.killed, self.killed)
        self.assertEqual(found, [(self.tests[0], self.survived), (self.tests[1], self.killed)])
        self.assertEqual(self.run_batch.call_args_list, [mock.call([self.tests[0]]), mock.call([self.tests[1]])])
        self.assertEqual(
            self.console.status.call_args_list,
            [mock.call("the label  running quick…"), mock.call("the label  running middle…")],
        )

    def test_a_mutant_that_no_test_detects_runs_them_all(self) -> None:
        found = self.run_until_detected(self.survived, self.survived, self.survived)
        self.assertEqual([test.name for test, _ in found], ["quick", "middle", "slow"])

    def test_each_test_that_ran_is_counted_for_the_estimate(self) -> None:
        self.run_until_detected(self.survived, self.killed, self.killed)
        self.assertEqual(self.runner.mutant_tests_run, 2)
        self.run_until_detected(self.survived, self.survived, self.survived)
        self.assertEqual(self.runner.mutant_tests_run, 5)

    def test_with_jobs_the_tests_of_a_batch_run_together_and_all_of_them_count(self) -> None:
        self.runner.options = RunOptions(jobs=2)
        self.runner.__dict__["scheduling"] = {}
        self.run_batch = self.runner.run_batch = mock.Mock(  # type: ignore[method-assign]
            side_effect=[[mock.sentinel.first, mock.sentinel.second], [mock.sentinel.third]]
        )
        self.runner.classify = mock.Mock(side_effect=[self.survived, self.killed, self.killed])  # type: ignore[method-assign]
        found = self.runner.run_until_detected(self.planned, self.tests, "the label")
        self.assertEqual(found, [(self.tests[0], self.survived), (self.tests[1], self.killed)])
        self.run_batch.assert_called_once_with(self.tests[:2])
        self.console.status.assert_called_once_with("the label  running quick, middle…")
        self.assertEqual(self.runner.mutant_tests_run, 2)

    def test_the_one_test_of_the_per_test_strategy_is_announced_run_classified_and_counted(self) -> None:
        self.classify = self.runner.classify = mock.Mock(return_value=self.killed)  # type: ignore[method-assign]
        with mock.patch("mutant_strain.runner.ctest.run_test", return_value=mock.sentinel.run) as run_test:
            outcome = self.runner.run_mutated("unit", 10.0, self.planned, "the label")
        self.assertIs(outcome, self.killed)
        self.console.status.assert_called_once_with("the label  running unit…")
        run_test.assert_called_once_with(Path("/build"), "unit", 10.0)
        self.classify.assert_called_once_with(mock.sentinel.run, mock.sentinel.coverage, self.planned)
        self.assertEqual(self.runner.mutant_tests_run, 1)


class RunTestTest(unittest.TestCase):
    """What the per-test strategy records and shows of each mutant of a test, the ones it skips among them."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.spared = Counter()
        self.runner.run_baseline = lambda test, events: 0.5  # type: ignore[method-assign]
        self.runner.record = mock.Mock()  # type: ignore[method-assign]
        self.runner.rebuild_if_mutated = mock.Mock()  # type: ignore[method-assign]
        self.start_mutant = self.runner.start_mutant = mock.Mock()  # type: ignore[method-assign]
        self.finish_estimate = self.runner.finish_estimate = mock.Mock()  # type: ignore[method-assign]
        self.show_mutant = self.runner.show_mutant = mock.Mock()  # type: ignore[method-assign]
        source = mock.Mock()
        source.text = "the source"
        source.coverage.lines = {MUTANT.line: mock.sentinel.line_coverage}
        source.coverage.function_at.return_value = "less(int, int)"
        self.other = replace(MUTANT, replacement=">=")
        in_an_assertion = Suppressions(assertions=((MUTANT.offset, MUTANT.offset + 1, "MY_ASSERT"),))
        planned = [PlannedMutant(source, in_an_assertion, mutant) for mutant in (MUTANT, self.other)]
        self.runner.plan_test = lambda test, duration: planned  # type: ignore[method-assign]
        # The first mutant survives. An earlier test killed the second, so this test is not given it.
        survives = Outcome(MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, "survived")
        self.outcome_for = self.runner.outcome_for = mock.Mock(side_effect=[survives, None])  # type: ignore[method-assign]
        self.results = self.runner.run_test("unit", mock.sentinel.events)

    def test_a_mutant_the_test_ran_on_is_a_result_and_one_it_was_not_given_is_counted_as_spared(self) -> None:
        survived = (MutantState.SURVIVED, SurvivorKind.NOT_DETECTED)
        result = MutantResult(MUTANT, "unit", *survived, function="less(int, int)", assertion="MY_ASSERT")
        self.assertEqual(self.results, [result])
        self.console.mutant_evaluated.assert_called_once_with(result, "the source", mock.sentinel.line_coverage)
        self.assertEqual(self.runner.spared, {"unit": 1})

    def test_each_mutant_is_started_and_finished_under_its_place_in_the_queue(self) -> None:
        self.assertEqual(
            self.start_mutant.call_args_list,
            [mock.call(0, "the source", MUTANT), mock.call(1, "the source", self.other)],
        )
        self.assertEqual(self.finish_estimate.call_args_list, [mock.call(0), mock.call(1)])
        self.assertEqual(
            self.console.mutant_finished.call_args_list, [mock.call(0, MutantState.SURVIVED), mock.call(1, "skipped")]
        )

    def test_each_mutant_is_shown_with_its_number_and_a_skipped_one_with_the_reason(self) -> None:
        self.assertEqual(
            [call.args[4] for call in self.outcome_for.call_args_list],
            ["  [1/2] src/a.cpp:3:11 [ror] `<` → `<=`", "  [2/2] src/a.cpp:3:11 [ror] `<` → `>=`"],
        )
        self.assertEqual(
            self.show_mutant.call_args_list,
            [
                mock.call("[1/2]", MUTANT, MutantState.SURVIVED, "survived"),
                mock.call("[2/2]", self.other, "skipped", "already killed by an earlier test"),
            ],
        )


class PlanTest(unittest.TestCase):
    """What a test is planned to run on, in the per-test strategy."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.config = Config()
        self.slow = replace(MUTANT, file="src/a.cpp")
        self.fast = replace(MUTANT, file="src/b.cpp")

    def planned(self, mutant: Mutant) -> PlannedMutant:
        return PlannedMutant(mock.Mock(path=Path("/project") / mutant.file), Suppressions(), mutant)

    def plan_test(self, order: Order, units: dict[str, int]) -> list[PlannedMutant]:
        """Plans the test `unit`, whose target is `unit_tests`, on a mutant of b.cpp and then one of a.cpp."""
        self.runner.options = RunOptions(order=order)
        self.runner.coverage_of = lambda test: {}  # type: ignore[method-assign]
        self.runner.source_files = lambda test, coverage: mock.sentinel.sources  # type: ignore[method-assign]
        self.runner.targets_for = lambda tests: [f"{test}_tests" for test in tests]  # type: ignore[method-assign]
        self.runner.units_rebuilt = lambda path, targets: units[f"{path.name} of {targets}"]  # type: ignore[method-assign]
        self.plan_mutants = self.runner.plan_mutants = mock.Mock(  # type: ignore[method-assign]
            return_value=[self.planned(self.fast), self.planned(self.slow)]
        )
        self.start_estimate = self.runner.start_estimate = mock.Mock()  # type: ignore[method-assign]
        return self.runner.plan_test("unit", 0.5)

    def test_the_mutants_are_planned_in_the_order_that_was_asked_for(self) -> None:
        self.runner.build_times = BuildTimes()
        self.runner.build_times.observe("src/a.cpp", 5.0)
        self.runner.build_times.observe("src/b.cpp", 1.0)

        planned = self.plan_test(Order.SOURCE, {"a.cpp of ['unit_tests']": 1, "b.cpp of ['unit_tests']": 1})

        # By cost the mutant of the file that builds fastest would come first.
        self.assertEqual([entry.mutant for entry in planned], [self.slow, self.fast])
        self.console.plan.assert_called_once_with([self.slow, self.fast])
        self.plan_mutants.assert_called_once_with(mock.sentinel.sources, ["unit_tests"])
        self.start_estimate.assert_called_once_with([[0.5], [0.5]], ["src/a.cpp", "src/b.cpp"], [1, 1])

    def test_by_cost_the_mutants_that_rebuild_the_fewest_translation_units_of_the_target_of_the_test_come_first(
        self,
    ) -> None:
        self.runner.build_times = BuildTimes(jobs=4)

        planned = self.plan_test(Order.COST, {"a.cpp of ['unit_tests']": 1, "b.cpp of ['unit_tests']": 7})

        self.assertEqual([entry.mutant for entry in planned], [self.slow, self.fast])
        self.start_estimate.assert_called_once_with([[0.5], [0.5]], ["src/a.cpp", "src/b.cpp"], [1, 7])

    def test_by_cost_the_mutants_of_the_file_that_builds_fastest_come_first_once_builds_are_timed(self) -> None:
        self.runner.build_times = BuildTimes()
        self.runner.build_times.observe("src/a.cpp", 5.0)
        self.runner.build_times.observe("src/b.cpp", 1.0)

        planned = self.plan_test(Order.COST, {"a.cpp of ['unit_tests']": 1, "b.cpp of ['unit_tests']": 1})

        self.assertEqual([entry.mutant for entry in planned], [self.fast, self.slow])

    def test_by_effectiveness_the_mutants_of_the_most_effective_class_come_first_however_long_they_build(self) -> None:
        self.runner.build_times = BuildTimes()
        self.runner.build_times.observe("src/a.cpp", 5.0)
        self.runner.build_times.observe("src/b.cpp", 1.0)
        self.fast = replace(self.fast, operator="aor", original="+", replacement="-")

        planned = self.plan_test(Order.EFFECTIVENESS, {"a.cpp of ['unit_tests']": 1, "b.cpp of ['unit_tests']": 1})

        self.assertEqual([entry.mutant for entry in planned], [self.slow, self.fast])

    def test_a_test_with_nothing_to_mutate_gets_a_note_that_says_so(self) -> None:
        self.assertEqual(self.runner.plan_mutants([], ["unit_tests"]), [])
        self.console.note.assert_called_once_with("no mutants on the lines this test executes")

    def source(self) -> mock.Mock:
        source = mock.Mock(path=Path("/project/src/a.cpp"), relative="src/a.cpp")
        source.text = "bool less(int a, int b) { return a < b; }\n"
        source.coverage.executed_lines.return_value = [1]
        self.runner.mutants_for = lambda source: [MUTANT]  # type: ignore[method-assign]
        return source

    def test_a_test_with_mutants_gets_a_note_of_each_file_and_no_other(self) -> None:
        self.runner.units_rebuilt = mock.Mock(return_value=1)  # type: ignore[method-assign]
        source = self.source()
        self.assertEqual([entry.mutant for entry in self.runner.plan_mutants([source], ["unit_tests"])], [MUTANT])
        self.console.note.assert_called_once_with("src/a.cpp: 1 mutant on 1 line")
        self.runner.units_rebuilt.assert_called_once_with(Path("/project/src/a.cpp"), ["unit_tests"])

    def test_the_note_of_a_file_says_how_many_translation_units_each_of_its_mutants_rebuilds(self) -> None:
        self.runner.units_rebuilt = mock.Mock(return_value=12)  # type: ignore[method-assign]
        self.runner.plan_mutants([self.source()], ["unit_tests"])
        self.console.note.assert_called_once_with("src/a.cpp: 1 mutant on 1 line, each rebuilds 12 translation units")

    def test_a_mutant_that_the_configuration_names_is_ignored_and_says_where(self) -> None:
        self.runner.config = Config(ignored_mutants=frozenset({MUTANT.id}))
        self.assertEqual(
            self.runner.ignored_outcome(self.planned(MUTANT)),
            Outcome(MutantState.IGNORED, detail="ignored in mutant_strain.toml"),
        )
        self.assertIsNone(self.runner.ignored_outcome(self.planned(self.fast)))


class BannerTest(unittest.TestCase):
    def test_a_run_starts_with_which_tool_it_is_and_the_folders_it_works_in(self) -> None:
        runner = object.__new__(Runner)
        console = runner.console = mock.Mock()
        console.paint.side_effect = lambda text, style: f"<{style}>{text}</>"
        runner.source_dir, runner.build_dir = Path("/work/project"), Path("/work/build")
        runner.options = RunOptions(report_dir=Path("out"))
        with mock.patch("mutant_strain.runner.describe", return_value="mutant_strain 1.2.3 (abc1234)"):
            runner.show_banner()
        console.line.assert_called_once_with(
            f"<{BOLD}>mutant_strain 1.2.3 (abc1234)</> <{DIM}>mutation testing for CMake/CTest</>"
        )
        self.assertEqual(
            console.field.call_args_list,
            [
                mock.call("source", "/work/project", 7),
                mock.call("build", "/work/build", 7),
                mock.call("reports", "out", 7),
            ],
        )


class MutantsForTest(unittest.TestCase):
    def mutants(
        self, options: RunOptions, config: Config, file: str, text: str, executed: Sequence[int]
    ) -> list[Mutant]:
        """The mutants of `text`, the source `file` of which the lines `executed` ran, in a run of `options`."""
        runner = object.__new__(Runner)
        runner.engine = Engine.LEXER
        runner.options = options
        runner.config = config
        runner.since = None
        runner.sites = {}
        runner.statements = {}
        runner.compile_time_candidates = {}
        runner.runtime_lines = {}
        coverage = FileCoverage({line: LineCoverage(1, 0, 0) for line in executed})
        return runner.mutants_for(SourceFile(Path("/work", file), file, text, coverage))

    def test_the_mutants_of_a_source_are_of_the_classes_the_project_asks_for(self) -> None:
        mutants = self.mutants(
            RunOptions(Path("/work/build")),
            Config(operators=("bor",)),
            "src/a.cpp",
            "int f(int a) { return a + 1 & 3; }",
            [1],
        )

        self.assertEqual([mutant.replacement for mutant in mutants], ["|"])

    def test_the_statements_of_a_source_have_mutants_but_not_the_calls_of_assertions(self) -> None:
        config = Config(operators=("sdl", "rvr"), assertions=("check",))
        text = "bool f(int* p) { check(p); *p = 1; return p; }"
        mutants = self.mutants(RunOptions(Path("/work/build")), config, "src/a.c", text, [1])

        self.assertEqual(
            [(mutant.operator, mutant.replacement) for mutant in mutants],
            [("sdl", "if (0) { *p = 1; }"), ("rvr", "!(p)")],
        )

    def test_a_line_that_another_unit_runs_is_not_one_only_evaluated_at_compile_time(self) -> None:
        runner = object.__new__(Runner)
        runner.engine = Engine.LEXER
        runner.options = RunOptions(Path("/work/build"))
        runner.config = Config()
        runner.since = None
        runner.sites = {}
        runner.statements = {}
        runner.compile_time_candidates = {}
        runner.runtime_lines = {}
        text = "constexpr int twice(int v) {\n  return v * 2;\n}\n"
        for executed in ([], [1, 2]):
            coverage = FileCoverage({line: LineCoverage(1, 0, 0) for line in executed})
            runner.mutants_for(SourceFile(Path("/work/src/a.h"), "src/a.h", text, coverage))

        self.assertEqual(runner.not_mutated_at_compile_time(), [])

    def test_a_body_that_only_runs_at_compile_time_is_left_at_once_where_its_function_is_named(self) -> None:
        text = "constexpr void set(int& v)\n{\n  v = 1;\n  w = 2;\n}\n"
        options = RunOptions(Path("/work/build"), compile_time=True)
        mutants = self.mutants(options, Config(operators=("sdl",)), "src/a.cpp", text, [])

        self.assertEqual([(mutant.line, mutant.replacement) for mutant in mutants][:1], [(2, "{ return;")])

    def test_the_mutants_of_a_line_are_no_more_than_the_run_allows(self) -> None:
        text = "int f(int a) { return a + 1 & 3; }\nint g(int a) { return a - 1; }\n"
        mutants = self.mutants(RunOptions(Path("/work/build"), max_per_line=1), Config(), "src/a.cpp", text, [1, 2])

        # A returned value ranks above an arithmetic operator.
        self.assertEqual(
            [(mutant.line, mutant.replacement) for mutant in mutants], [(1, "(a + 1 & 3) == 0"), (2, "(a - 1) == 0")]
        )


class FindSitesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.runner.engine = Engine.CPPCHECK
        self.runner.database = CompilationDatabase([])
        self.runner.compiled = {}
        self.console = self.runner.console = mock.Mock()
        self.source = SourceFile(
            Path("/work/src/a.cpp"), "src/a.cpp", "bool f(int a) { return a < 1; }", FileCoverage()
        )

    def test_the_engine_of_the_run_is_given_the_text_of_the_source(self) -> None:
        with mock.patch("mutant_strain.runner.operator_sites", return_value=mock.sentinel.sites) as operator_sites:
            self.assertIs(self.runner.find_sites(self.source), mock.sentinel.sites)
        operator_sites.assert_called_once_with(Engine.CPPCHECK, self.source.text)

    def compiles(self, *sources: str) -> None:
        """The build has a command for each of `sources`."""
        self.runner.database = CompilationDatabase(
            CompileCommand(Path("/work/build"), Path(source), ("g++", "-c", source)) for source in sources
        )

    def preprocessing_of(self, path: str) -> tuple[Path | None, Path] | None:
        """The source of the command whose preprocessing the run asks for `path`, and the file it asks it for."""
        with mock.patch.object(
            CompileCommand, "preprocessing", autospec=True, return_value=mock.sentinel.preprocessing
        ) as preprocessing:
            found = self.runner.preprocessing_of(Path(path))
        if found is None:
            preprocessing.assert_not_called()
            return None
        self.assertIs(found, mock.sentinel.preprocessing)
        (command, file), _ = preprocessing.call_args
        return command.file, file

    def test_cppcheck_reads_a_source_as_the_command_that_compiles_it(self) -> None:
        self.compiles("/work/src/a.cpp")
        self.assertEqual(self.preprocessing_of("/work/src/a.cpp"), (Path("/work/src/a.cpp"), Path("/work/src/a.cpp")))

    def test_cppcheck_reads_a_header_as_the_command_of_the_first_source_that_includes_it(self) -> None:
        self.compiles("/work/src/a.cpp", "/work/src/b.cpp", "/work/src/c.cpp")
        header = Path("/work/include/a.hpp")
        self.runner.compiled = {
            Path("/work/build/c.o"): frozenset({Path("/work/src/c.cpp"), header}),
            Path("/work/build/b.o"): frozenset({Path("/work/src/b.cpp"), header}),
            Path("/work/build/a.o"): frozenset({Path("/work/src/a.cpp")}),
        }
        self.assertEqual(self.preprocessing_of(str(header)), (Path("/work/src/b.cpp"), header))

    def test_a_file_that_the_build_does_not_read_is_read_alone(self) -> None:
        self.compiles("/work/src/a.cpp")
        self.runner.compiled = {Path("/work/build/a.o"): frozenset({Path("/work/src/a.cpp")})}
        self.assertIsNone(self.preprocessing_of("/work/include/unused.hpp"))

    def test_a_run_that_has_not_read_the_build_reads_a_header_alone(self) -> None:
        with mock.patch("mutant_strain.runner.os.cpu_count", return_value=1):
            self.runner.know_nothing_of_the_build()
        self.assertIsNone(self.preprocessing_of("/work/include/a.hpp"))

    def test_only_cppcheck_reads_a_source_as_the_build_does(self) -> None:
        self.compiles("/work/src/a.cpp")
        for engine in (Engine.LEXER, Engine.TREE_SITTER):
            with self.subTest(engine=engine):
                self.runner.engine = engine
                self.assertIsNone(self.preprocessing_of("/work/src/a.cpp"))

    def test_the_engine_is_given_how_the_build_reads_the_source(self) -> None:
        preprocessing = Preprocessing((Path("/work/src"),), ("-DA=1",), is_c=False)
        with (
            mock.patch.object(self.runner, "preprocessing_of", return_value=preprocessing) as preprocessing_of,
            mock.patch("mutant_strain.runner.operator_sites", return_value=mock.sentinel.sites) as operator_sites,
        ):
            self.runner.find_sites(self.source)
        preprocessing_of.assert_called_once_with(self.source.path)
        operator_sites.assert_called_once_with(Engine.CPPCHECK, self.source.text, preprocessing)
        self.console.note.assert_not_called()

    def test_a_source_that_cppcheck_cannot_parse_as_the_build_reads_it_is_read_alone(self) -> None:
        preprocessing = Preprocessing((Path("/work/src"),), ("-DA=1",), is_c=False)
        cannot_parse = EngineError("cppcheck cannot parse it, /work/include/b.hpp:3: syntax error [syntaxError]")
        with (
            mock.patch.object(self.runner, "preprocessing_of", return_value=preprocessing),
            mock.patch(
                "mutant_strain.runner.operator_sites", side_effect=[cannot_parse, mock.sentinel.sites]
            ) as operator_sites,
        ):
            self.assertIs(self.runner.find_sites(self.source), mock.sentinel.sites)
        self.assertEqual(
            operator_sites.call_args_list,
            [
                mock.call(Engine.CPPCHECK, self.source.text, preprocessing),
                mock.call(Engine.CPPCHECK, self.source.text),
            ],
        )
        self.console.note.assert_called_once_with(
            "src/a.cpp: cppcheck cannot parse it, /work/include/b.hpp:3: syntax error [syntaxError], with what the "
            "build gives the preprocessor; it is read alone"
        )

    def test_a_source_the_engine_cannot_parse_is_named_with_the_way_around_it(self) -> None:
        cannot_parse = EngineError("cppcheck cannot parse it, line 3")
        with mock.patch("mutant_strain.runner.operator_sites", side_effect=cannot_parse):
            with self.assertRaises(RunError) as refused:
                self.runner.find_sites(self.source)
        self.assertEqual(str(refused.exception), "src/a.cpp: cppcheck cannot parse it, line 3, or pass --engine lexer")
        self.assertIs(refused.exception.__cause__, cannot_parse)


ASAN_MISSING = "fails in 2 translation unit(s), e.g. src/a.cpp"
ADVICE = "rebuild with the flags from the README or pass --safety-nets=warn"


class CheckSafetyNetsTest(unittest.TestCase):
    """What a run does about each safety net the build lacks, by the level the net is set to."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.config = Config()
        self.runner.options = RunOptions()
        self.failures: dict[SafetyNet, str] = {}
        self.safety_net_failures = mock.Mock(side_effect=lambda commands: self.failures)
        self.runner.safety_net_failures = self.safety_net_failures  # type: ignore[method-assign]

    def check(self) -> None:
        self.runner.check_safety_nets([mock.sentinel.command])

    def others(self, *failing: SafetyNet) -> list[SafetyNet]:
        return [net for net in SafetyNet if net not in failing]

    def test_nets_that_all_hold_are_one_step_and_the_console_is_told(self) -> None:
        self.check()
        self.safety_net_failures.assert_called_once_with([mock.sentinel.command])
        self.assertEqual(
            self.console.mock_calls,
            [
                mock.call.safety_nets_checked([], list(SafetyNet)),
                mock.call.step(
                    "safety nets that hold for the whole build: asan, ubsan, stdlib_assertions, auto_var_init, "
                    "ndebug, optimization, partial_coverage, unity_build, lto"
                ),
            ],
        )

    def test_a_missing_net_that_hides_bugs_ends_the_run_with_each_reason_and_the_way_out(self) -> None:
        self.failures = {SafetyNet.UBSAN: "fails for the whole build", SafetyNet.ASAN: ASAN_MISSING}
        with self.assertRaises(RunError) as refused:
            self.check()
        self.assertEqual(
            str(refused.exception),
            "\n".join(
                [
                    describe_safety_net(SafetyNet.ASAN, ASAN_MISSING),
                    describe_safety_net(SafetyNet.UBSAN, "fails for the whole build"),
                    ADVICE,
                ]
            ),
        )
        self.console.safety_nets_checked.assert_not_called()

    def test_a_missing_net_that_only_costs_speed_is_a_warning_and_the_run_goes_on(self) -> None:
        self.failures = {SafetyNet.LTO: "fails for the whole build"}
        self.check()
        relaxed = RelaxedSafetyNet(SafetyNet.LTO, Level.WARN, "fails for the whole build")
        self.assertEqual(
            self.console.mock_calls,
            [
                mock.call.warn(describe_safety_net(SafetyNet.LTO, "fails for the whole build")),
                mock.call.safety_nets_checked([relaxed], self.others(SafetyNet.LTO)),
                mock.call.step(
                    "safety nets that hold for the whole build: asan, ubsan, stdlib_assertions, auto_var_init, "
                    "ndebug, optimization, partial_coverage, unity_build"
                ),
            ],
        )

    def test_a_net_the_settings_ignore_is_only_a_note(self) -> None:
        self.runner.config = Config(safety_nets={"asan": "ignore"})
        self.failures = {SafetyNet.ASAN: ASAN_MISSING}
        self.check()
        self.console.note.assert_called_once_with("safety net asan is missing but ignored by configuration")
        self.console.warn.assert_not_called()
        self.console.safety_nets_checked.assert_called_once_with(
            [RelaxedSafetyNet(SafetyNet.ASAN, Level.IGNORE, ASAN_MISSING)], self.others(SafetyNet.ASAN)
        )

    def test_the_level_on_the_command_line_is_the_level_of_every_net(self) -> None:
        self.runner.options = RunOptions(safety_nets=Level.WARN)
        self.failures = dict.fromkeys(SafetyNet, "fails for the whole build")
        self.check()
        self.assertEqual(self.console.warn.call_count, len(SafetyNet))
        self.console.safety_nets_checked.assert_called_once_with(
            [RelaxedSafetyNet(net, Level.WARN, "fails for the whole build") for net in SafetyNet], []
        )
        # No net holds, so there is none to list.
        self.console.step.assert_not_called()


class EngineOfTheRunTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.options = RunOptions(engine=Engine.CPPCHECK)

    def test_the_engine_that_was_asked_for_is_resolved_and_shown(self) -> None:
        with mock.patch("mutant_strain.runner.resolve_engine", return_value=Engine.LEXER) as resolve_engine:
            self.assertIs(self.runner.resolve_engine(), Engine.LEXER)
        resolve_engine.assert_called_once_with(Engine.CPPCHECK)
        self.console.step.assert_called_once_with("mutation engine: lexer")

    def test_an_engine_that_is_missing_ends_the_run_with_the_way_around_it(self) -> None:
        missing = EngineError("the cppcheck engine needs cppcheck on PATH")
        with mock.patch("mutant_strain.runner.resolve_engine", side_effect=missing):
            with self.assertRaises(RunError) as refused:
                self.runner.resolve_engine()
        self.assertEqual(str(refused.exception), "the cppcheck engine needs cppcheck on PATH, or pass --engine lexer")
        self.assertIs(refused.exception.__cause__, missing)
        self.console.step.assert_not_called()


class CoverMutantsTest(unittest.TestCase):
    """The per-mutant plan: each mutant once, with the tests that execute its line and what its build compiles."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.runner.config = Config()
        self.runner.options = RunOptions(order=Order.SOURCE)
        self.runner.build_times = BuildTimes(jobs=4)
        text = "bool less(int a, int b) { return a < b; }\n"
        self.source = SourceFile(Path("/project/src/a.cpp"), "src/a.cpp", text, mock.sentinel.coverage)
        self.header = SourceFile(Path("/project/include/a.hpp"), "include/a.hpp", text, mock.sentinel.coverage)
        self.in_header = replace(MUTANT, file="include/a.hpp")
        mutants = {"src/a.cpp": [MUTANT], "include/a.hpp": [self.in_header]}
        self.runner.mutants_for = lambda source: mutants[source.relative]  # type: ignore[method-assign]
        self.runner.targets_for = lambda tests: [f"{test}_program" for test in tests]  # type: ignore[method-assign]
        self.units_rebuilt = self.runner.units_rebuilt = mock.Mock(  # type: ignore[method-assign]
            side_effect=lambda path, targets: len(targets) * (9 if path.suffix == ".hpp" else 1)
        )
        self.tests = [
            BaselinedTest("slow", 2.0, [self.source, self.header]),
            BaselinedTest("quick", 0.5, [self.source]),
            BaselinedTest("as_quick", 0.5, [self.source]),
        ]

    def cover(self) -> list[tuple[Mutant, list[tuple[str, float]], int]]:
        return [
            (entry.planned.mutant, [(test.name, test.duration) for test in entry.tests], entry.units)
            for entry in self.runner.cover_mutants(self.tests)
        ]

    def test_each_mutant_comes_once_with_the_tests_that_cover_it_the_fastest_first_and_then_by_name(self) -> None:
        self.assertEqual(
            self.cover(),
            [
                (self.in_header, [("slow", 2.0)], 9),
                (MUTANT, [("as_quick", 0.5), ("quick", 0.5), ("slow", 2.0)], 3),
            ],
        )

    def test_a_mutant_rebuilds_the_translation_units_of_its_file_in_the_targets_of_its_tests(self) -> None:
        self.cover()
        self.assertEqual(
            self.units_rebuilt.call_args_list,
            [
                mock.call(Path("/project/src/a.cpp"), ["as_quick_program", "quick_program", "slow_program"]),
                mock.call(Path("/project/include/a.hpp"), ["slow_program"]),
            ],
        )

    def test_each_test_reads_the_source_it_covers_and_a_mutant_is_planned_with_its_suppressions(self) -> None:
        [in_header, in_source] = self.runner.cover_mutants(self.tests)
        self.assertEqual((in_header.planned.source, in_source.planned.source), (self.header, self.source))
        self.assertEqual({test.source for test in in_source.tests}, {self.source})
        self.assertEqual(in_source.planned.suppressed, Suppressions())

    def test_by_cost_the_mutant_that_rebuilds_the_fewest_translation_units_comes_first(self) -> None:
        self.runner.options = RunOptions(order=Order.COST)
        self.assertEqual([mutant for mutant, _, _ in self.cover()], [MUTANT, self.in_header])


class PlanCoveredMutantsTest(unittest.TestCase):
    """What a per-mutant run says of its mutants before the first is built."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.bundled = self.runner.warn_about_bundled_code = mock.Mock()  # type: ignore[method-assign]

    def test_the_mutants_of_each_file_are_counted_under_a_heading_and_planned_in_their_order(self) -> None:
        mutants = [MUTANT, replace(MUTANT, line=4), replace(MUTANT, file="src/b.cpp")]
        self.runner.plan_covered_mutants([covered(mutant, 1.0) for mutant in mutants])
        self.console.heading.assert_called_once_with("Mutants")
        self.assertEqual(
            self.console.note.call_args_list,
            [mock.call("src/a.cpp: 2 mutants on 2 lines"), mock.call("src/b.cpp: 1 mutant on 1 line")],
        )
        self.bundled.assert_called_once_with(mutants)
        self.console.plan.assert_called_once_with(mutants)

    def test_a_file_whose_mutants_rebuild_more_than_one_translation_unit_says_how_many(self) -> None:
        header = replace(MUTANT, file="include/a.hpp")
        widely, narrowly = replace(MUTANT, file="include/b.hpp"), replace(MUTANT, file="include/b.hpp", line=9)
        self.runner.plan_covered_mutants(
            [
                covered(MUTANT, 1.0, units=1),
                covered(header, 1.0, units=22),
                covered(replace(header, line=4), 1.0, units=22),
                covered(widely, 1.0, units=9),
                covered(narrowly, 1.0, units=2),
            ]
        )
        self.assertEqual(
            self.console.note.call_args_list,
            [
                mock.call("src/a.cpp: 1 mutant on 1 line"),
                mock.call("include/a.hpp: 2 mutants on 2 lines, each rebuilds 22 translation units"),
                mock.call("include/b.hpp: 2 mutants on 2 lines, each rebuilds up to 9 translation units"),
            ],
        )

    def test_the_plan_is_that_of_all_tests_and_not_of_the_last_one_baselined(self) -> None:
        self.runner.plan_covered_mutants([covered(MUTANT, 1.0)])
        hooks = [call for call in self.console.mock_calls if call[0] in ("stage_started", "plan")]
        self.assertEqual(hooks, [mock.call.stage_started("all tests"), mock.call.plan([MUTANT])])

    def test_without_a_mutant_it_says_that_the_tests_execute_none(self) -> None:
        self.runner.plan_covered_mutants([])
        self.console.heading.assert_called_once_with("Mutants")
        self.console.note.assert_called_once_with("no mutants on the lines the tests execute")
        self.console.plan.assert_called_once_with([])


class RunTestsTest(unittest.TestCase):
    """The per-test strategy: one test after the other, each with all the mutants it covers."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        results = {"unit": [mock.sentinel.result_of_unit], "integration": []}
        self.run_test = self.runner.run_test = mock.Mock(  # type: ignore[method-assign]
            side_effect=lambda test, events: results[test]
        )
        self.show_test_summary = self.runner.show_test_summary = mock.Mock()  # type: ignore[method-assign]

    def test_each_test_is_announced_to_the_console_with_its_number(self) -> None:
        self.runner.run_tests(["unit", "integration"], mock.sentinel.events)
        self.assertEqual(
            self.console.stage_started.call_args_list,
            [mock.call("Test 1/2: unit"), mock.call("Test 2/2: integration")],
        )
        self.assertEqual(
            self.console.heading.call_args_list, [mock.call("Test 1/2: unit"), mock.call("Test 2/2: integration")]
        )

    def test_each_test_runs_its_mutants_and_its_summary_leaves_room_for_the_longest_name(self) -> None:
        self.runner.run_tests(["unit", "integration"], mock.sentinel.events)
        events = mock.sentinel.events
        self.assertEqual(self.run_test.call_args_list, [mock.call("unit", events), mock.call("integration", events)])
        self.assertEqual(
            self.show_test_summary.call_args_list,
            [mock.call("unit", [mock.sentinel.result_of_unit], len("integration")), mock.call("integration", [], 11)],
        )

    def test_with_several_tests_the_run_says_how_often_a_mutant_may_be_built(self) -> None:
        self.runner.run_tests(["unit", "integration"], mock.sentinel.events)
        self.console.note.assert_called_once_with(
            "--strategy per-test builds a mutant again for each test that covers it, up to 2 times here; "
            "per-mutant, the default, builds it once"
        )

    def test_with_one_test_a_mutant_is_built_once_and_nothing_is_said(self) -> None:
        self.runner.run_tests(["unit"], mock.sentinel.events)
        self.console.note.assert_not_called()


class BuildMutantTest(unittest.TestCase):
    """What a mutant that does not build is taken for, from what the build printed."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.runner.console = mock.Mock()
        self.failures = self.runner.build_failures = mock.Mock()
        self.observe_build = self.runner.observe_build = mock.Mock()  # type: ignore[method-assign]
        self.units_rebuilt = self.runner.units_rebuilt = mock.Mock(return_value=3)  # type: ignore[method-assign]
        self.planned = PlannedMutant(mock.Mock(path=Path("/project/src/a.cpp")), Suppressions(), MUTANT)

    def build(self, failure: tuple[str, str] | None) -> Outcome | None:
        self.build_failure = self.runner.build_failure = mock.Mock(return_value=failure)  # type: ignore[method-assign]
        return self.runner.build_mutant(self.planned, ["unit_tests"], "the label")

    def test_a_mutant_that_builds_has_no_outcome_yet_and_the_time_of_its_build_is_kept_for_its_file(self) -> None:
        self.assertIsNone(self.build(None))
        [[planned, targets, label, environ]] = [call.args for call in self.build_failure.call_args_list]
        self.assertEqual((planned, targets, label), (self.planned, ["unit_tests"], "the label"))
        self.assertEqual(environ.keys(), {"GCOV_PREFIX", "GCOV_PREFIX_STRIP"})
        [[file, seconds, units]] = [call.args for call in self.observe_build.call_args_list]
        self.assertEqual((file, units), ("src/a.cpp", 3))
        self.assertTrue(0 <= seconds < 60, seconds)
        self.units_rebuilt.assert_called_once_with(Path("/project/src/a.cpp"), ["unit_tests"])

    def test_the_folder_its_build_writes_coverage_data_to_says_whose_it_is_and_is_gone_after_the_build(self) -> None:
        self.build(None)
        aside = Path(self.build_failure.call_args.args[-1]["GCOV_PREFIX"])
        self.assertTrue(aside.name.startswith("mutant_strain-build-"), aside)
        self.assertFalse(aside.exists())

    def test_a_failed_static_assert_is_a_kill_at_compile_time_with_the_error_as_its_detail(self) -> None:
        outcome = self.build(("does not compile", "a.cpp:12:25: error: static assertion failed\n"))
        self.assertEqual(outcome, Outcome(MutantState.KILLED_AT_COMPILE_TIME, detail="static assertion failed"))
        self.failures.add_compile_time_kill.assert_called_once_with(MUTANT, "static assertion failed")

    def test_warnings_that_alone_reject_the_mutant_are_all_named(self) -> None:
        diagnostics = (
            "a.cpp:1:50: error: suggest parentheses around ‘&&’ within ‘||’ [-Werror=parentheses]\n"
            "a.cpp:2:10: error: comparison of integer expressions of different signedness [-Werror=sign-compare]\n"
        )
        reason = "rejected by -Werror=parentheses, -Werror=sign-compare"
        self.assertEqual(
            self.build(("does not compile", diagnostics)), Outcome(MutantState.REJECTED_BY_WARNING, detail=reason)
        )
        self.failures.add_warning_rejection.assert_called_once_with(MUTANT, reason)


class BaselineTestsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        durations = {"first": None, "second": 0.5, "third": 0.25}
        self.runner.run_baseline = lambda test, events: durations[test]  # type: ignore[method-assign]
        self.runner.coverage_of = lambda test: {}  # type: ignore[method-assign]
        self.runner.source_files = lambda test, coverage: []  # type: ignore[method-assign]

    def test_each_test_is_announced_with_its_number_and_one_that_fails_does_not_end_the_baselines(self) -> None:
        baselined = self.runner.baseline_tests(["first", "second", "third"], mock.sentinel.events)
        self.assertEqual([(test.name, test.duration) for test in baselined], [("second", 0.5), ("third", 0.25)])
        self.assertEqual(
            self.console.heading.call_args_list,
            [mock.call("Baseline 1/3: first"), mock.call("Baseline 2/3: second"), mock.call("Baseline 3/3: third")],
        )
        # The TUI's header is told what the heading says: that this is a baseline, and of which test.
        self.assertEqual(
            self.console.stage_started.call_args_list,
            [mock.call("Baseline 1/3: first"), mock.call("Baseline 2/3: second"), mock.call("Baseline 3/3: third")],
        )


class RunBaselineTest(unittest.TestCase):
    """What the run says, records and decides of a test that is run without a mutant."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.coverage = self.runner.coverage = mock.Mock()
        self.runner.build_dir = Path("build")
        self.runner.options = RunOptions()
        self.events = mock.Mock()

    def baseline(self, result: RunResult) -> float | None:
        with mock.patch("mutant_strain.runner.ctest.run_test", return_value=result) as self.run_test:
            return self.runner.run_baseline("unit", self.events)

    def test_a_test_that_passes_is_timed_and_the_run_says_what_it_waits_for_meanwhile(self) -> None:
        self.assertEqual(self.baseline(RunResult(0, "", 4.5, False)), 4.5)
        # The counts of an earlier test are gone before this one runs, or they would be read as its coverage.
        self.assertEqual(
            self.coverage.mock_calls + self.console.mock_calls,
            [
                mock.call.reset(),
                mock.call.status("  running unit without mutation…"),
                mock.call.step("baseline passed in 4.50s; mutants time out after 14s"),
            ],
        )
        self.run_test.assert_called_once_with(Path("build"), "unit", 600.0)
        self.events.emit.assert_called_once_with("baseline", test="unit", duration=4.5, problem=None)

    def test_a_test_that_fails_by_itself_is_left_out_with_a_warning(self) -> None:
        self.assertIsNone(self.baseline(RunResult(8, "", 0.5, False)))
        self.console.warn.assert_called_once_with("test unit fails without mutation; excluding it")
        self.console.step.assert_not_called()
        self.events.emit.assert_called_once_with(
            "baseline", test="unit", duration=0.5, problem="fails without mutation"
        )

    def test_with_strict_a_test_that_fails_by_itself_ends_the_run(self) -> None:
        self.runner.options = RunOptions(strict=True)
        with self.assertRaises(RunError) as raised:
            self.baseline(RunResult(8, "", 0.5, False))
        self.assertEqual(
            str(raised.exception), "test unit fails without mutation; excluded tests are fatal with --strict"
        )
        self.console.warn.assert_not_called()


class RunTest(unittest.TestCase):
    """The order of a whole run, and what it passes from one step to the next, with a stand-in for each step."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.out = io.StringIO()
        self.runner.build_dir = Path("build")
        self.runner.results = [mock.sentinel.result]
        self.options(include="unit", exclude="slow")
        self.prepare = self.runner.prepare = mock.Mock()  # type: ignore[method-assign]
        self.run_strategy = self.runner.run_strategy = mock.Mock()  # type: ignore[method-assign]
        self.require_mutants = self.runner.require_mutants = mock.Mock()  # type: ignore[method-assign]
        self.report = self.runner.report = mock.Mock(return_value=0.5)  # type: ignore[method-assign]
        self.tests = ["unit_a", "unit_b"]

    def options(self, **options: object) -> None:
        self.runner.options = RunOptions(report_dir=Path("reports"), **options)  # type: ignore[arg-type]

    def run_it(self) -> int:
        with (
            mock.patch("mutant_strain.runner.time.monotonic", return_value=100.0),
            mock.patch("mutant_strain.runner.ctest.list_tests", return_value=self.tests) as self.list_tests,
            mock.patch("mutant_strain.runner.combine", return_value=mock.sentinel.combined) as self.combine,
            mock.patch("mutant_strain.runner.EventLog") as self.event_log,
        ):
            self.events = self.event_log.return_value.__enter__.return_value
            self.events.previous_results.return_value = {"a": 1, "b": 2, "c": 3}
            return self.runner.run()

    def test_the_selected_tests_are_run_and_what_they_found_is_reported(self) -> None:
        self.assertEqual(self.run_it(), 0)
        self.prepare.assert_called_once_with()
        self.list_tests.assert_called_once_with(Path("build"), "unit", "slow")
        self.run_strategy.assert_called_once_with(["unit_a", "unit_b"], self.events)
        self.combine.assert_called_once_with([mock.sentinel.result])
        self.require_mutants.assert_called_once_with(mock.sentinel.combined)
        self.report.assert_called_once_with(mock.sentinel.combined, self.events, "finished", 100.0)
        self.assertEqual(
            self.console.mock_calls, [mock.call.step("selected 2 tests: unit_a, unit_b"), mock.call.run_finished()]
        )

    def test_the_events_go_to_a_file_in_the_report_folder_and_nowhere_else(self) -> None:
        self.run_it()
        self.event_log.assert_called_once_with(Path("reports/events.jsonl"), None, False)

    def test_with_the_json_ui_the_events_are_also_what_the_run_prints(self) -> None:
        self.options(ui=UiMode.JSON)
        self.run_it()
        self.event_log.assert_called_once_with(Path("reports/events.jsonl"), self.runner.out, False)

    def test_a_resumed_run_keeps_the_events_and_says_how_many_results_it_reuses(self) -> None:
        self.options(resume=True)
        self.run_it()
        self.event_log.assert_called_once_with(Path("reports/events.jsonl"), None, True)
        self.assertEqual(
            self.console.step.call_args_list,
            [mock.call("selected 2 tests: unit_a, unit_b"), mock.call("resuming: 3 earlier results reused")],
        )

    def test_no_test_selected_ends_the_run_before_anything_is_written(self) -> None:
        self.tests = []
        with self.assertRaises(RunError) as raised:
            self.run_it()
        self.assertEqual(str(raised.exception), "no tests selected")
        self.event_log.assert_not_called()
        self.console.step.assert_not_called()

    def test_an_interrupted_run_reports_what_it_has_and_stays_interrupted(self) -> None:
        self.run_strategy.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_it()
        self.combine.assert_called_once_with([mock.sentinel.result])
        self.report.assert_called_once_with(mock.sentinel.combined, self.events, "interrupted", 100.0)
        self.require_mutants.assert_not_called()
        self.console.run_finished.assert_not_called()

    def test_the_exit_status_is_1_only_for_a_score_below_the_threshold(self) -> None:
        for score, threshold, expected in (
            (0.5, None, 0),
            (None, 80.0, 0),
            (0.5, 50.0, 0),
            (0.5, 40.0, 0),
            (0.5, 50.2, 1),
            (0.0, 0.5, 1),
        ):
            with self.subTest(score=score, threshold=threshold):
                self.options(threshold=threshold)
                self.report.return_value = score
                self.assertEqual(self.run_it(), expected)


class BuildRunsCodeTest(unittest.TestCase):
    """The warning for a build that runs the project's own code as one of its steps."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.warned_that_the_build_runs_code = False

    def test_it_names_the_programs_says_what_it_costs_and_comes_once(self) -> None:
        self.runner.warn_that_the_build_runs_code("sample_tests")
        self.runner.warn_that_the_build_runs_code("sample_tests")
        self.console.warn.assert_called_once_with(
            "the build runs the project's own code as one of its steps (sample_tests), and a mutant that fails there "
            "fails the build. It counts as killed, but nothing times it out and each one costs a build and a run: "
            "configure the build without that step if the project has an option for it"
        )

    def test_a_build_that_fails_after_its_programs_wrote_coverage_data_is_a_kill_that_names_them(self) -> None:
        programs = {name: Path("/build") / f"{name}.dir" for name in ("checks", "more_checks", "never_run")}
        self.runner.other_programs = OtherPrograms(
            {name: Target(name, frozenset(), objects, is_linked=True) for name, objects in programs.items()}
        )
        written = [programs[name] / "checks.cpp.gcda" for name in ("checks", "more_checks")]
        outcome = self.runner.detected_by_the_build("ninja: build stopped: subcommand failed.\n", written)
        self.assertEqual(
            outcome, Outcome(MutantState.KILLED, detail="the build failed when it ran checks, more_checks")
        )
        [message] = self.console.warn.call_args.args
        self.assertIn("as one of its steps (checks, more_checks), and", message)

    def test_a_build_that_a_sanitizer_report_is_in_is_a_kill_by_the_sanitizer_whatever_was_written(self) -> None:
        # A program that a signal ends, as dividing by zero does on x86, never gets to write its coverage data, so
        # which program it was is not known.
        self.runner.other_programs = OtherPrograms({})
        output = "sample.cpp:13:49: runtime error: division by zero\nninja: build stopped: subcommand failed.\n"
        self.assertEqual(
            self.runner.detected_by_the_build(output, []),
            Outcome(MutantState.KILLED_BY_SANITIZER, detail="a step of the build failed"),
        )
        self.console.warn.assert_called_once()

    def test_a_build_that_fails_with_no_coverage_data_written_and_no_sanitizer_report_just_does_not_build(self) -> None:
        self.assertIsNone(self.runner.detected_by_the_build("ninja: build stopped: subcommand failed.\n", []))
        self.console.warn.assert_not_called()

    def test_what_the_build_of_a_mutant_runs_writes_its_coverage_data_aside_which_is_how_the_kill_is_known(
        self,
    ) -> None:
        # The data files beside the objects are no evidence: they are there from the baseline, and the runtime of
        # LLVM's gcov changes one that exists through a mapping of it, which on macOS leaves its time as it was.
        objects = Path("/build/checks.dir")
        self.runner.other_programs = OtherPrograms({"checks": Target("checks", frozenset(), objects, is_linked=True)})
        self.runner.build_failures = mock.Mock()
        self.runner.observe_build = mock.Mock()  # type: ignore[method-assign]
        self.runner.units_rebuilt = mock.Mock(return_value=1)  # type: ignore[method-assign]

        def a_build_that_runs_checks(*arguments: object) -> tuple[str, str]:
            environ = arguments[-1]
            assert isinstance(environ, dict)
            aside = Path(environ["GCOV_PREFIX"]) / objects.relative_to(objects.anchor)
            aside.mkdir(parents=True)
            (aside / "checks.cpp.gcda").write_bytes(b"")
            return "build failed", "ninja: build stopped: subcommand failed.\n"

        self.runner.build_failure = mock.Mock(side_effect=a_build_that_runs_checks)  # type: ignore[method-assign]
        planned = PlannedMutant(mock.Mock(path=Path("/project/src/a.cpp")), Suppressions(), MUTANT)
        self.assertEqual(
            self.runner.build_mutant(planned, ["unit_tests"], "the label"),
            Outcome(MutantState.KILLED, detail="the build failed when it ran checks"),
        )
        self.runner.build_failures.add.assert_not_called()

    def test_it_names_no_program_when_none_is_known(self) -> None:
        self.runner.warn_that_the_build_runs_code("")
        [message] = self.console.warn.call_args.args
        self.assertTrue(
            message.startswith("the build runs the project's own code as one of its steps, and a "), message
        )


def covered(mutant: Mutant, *durations: float, units: int = 1) -> CoveredMutant:
    source = mock.sentinel.source
    return CoveredMutant(
        PlannedMutant(source, Suppressions(), mutant),
        [CoveringTest(f"test{number}", duration, source) for number, duration in enumerate(durations)],
        units,
    )


def program(name: str, *dependencies: str) -> Target:
    return Target(name, frozenset(), Path("/build/CMakeFiles") / f"{name}.dir", frozenset(dependencies), is_linked=True)


class UnitsRebuiltTest(unittest.TestCase):
    """How many translation units a mutant compiles again: those of the targets that are built for its tests."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.header, self.source = Path("/project/include/a.hpp"), Path("/project/src/a.cpp")
        # `headers` compiles nothing, as an interface library does.
        library = program("library", "headers")
        targets = [program("headers"), library, program("unit_tests", "library"), program("other_tests", "library")]
        self.runner.other_programs = OtherPrograms({target.name: target for target in targets})
        self.runner.units = {
            "library": Counter({self.header: 2, self.source: 1}),
            "unit_tests": Counter({self.header: 3}),
            "other_tests": Counter({self.header: 4}),
        }
        self.runner.units_built_for = {}

    def test_the_units_of_a_target_and_of_what_it_is_built_from_count(self) -> None:
        self.assertEqual(self.runner.units_rebuilt(self.header, ["unit_tests"]), 5)
        self.assertEqual(self.runner.units_rebuilt(self.source, ["unit_tests"]), 1)

    def test_a_target_that_two_targets_are_built_from_counts_once(self) -> None:
        self.assertEqual(self.runner.units_rebuilt(self.header, ["unit_tests", "other_tests"]), 9)

    def test_each_set_of_targets_has_its_own_units(self) -> None:
        self.assertEqual(self.runner.units_rebuilt(self.header, ["unit_tests"]), 5)
        self.assertEqual(self.runner.units_rebuilt(self.header, ["other_tests"]), 6)

    def test_without_a_target_everything_is_built(self) -> None:
        self.assertEqual(self.runner.units_rebuilt(self.header, []), 9)

    def test_a_file_that_the_build_recorded_nothing_about_is_in_no_unit(self) -> None:
        self.assertEqual(self.runner.units_rebuilt(Path("/project/include/unknown.hpp"), ["unit_tests"]), 0)

    def test_a_target_that_the_build_does_not_describe_has_no_units(self) -> None:
        self.assertEqual(self.runner.units_rebuilt(self.header, ["unit_tests", "undescribed"]), 5)

    def test_the_units_of_a_set_of_targets_are_added_up_once(self) -> None:
        self.runner.units_rebuilt(self.header, ["unit_tests"])
        self.runner.units = {}
        self.assertEqual(self.runner.units_rebuilt(self.header, ["unit_tests"]), 5)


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

    def test_no_target_is_named_so_that_everything_is_rebuilt_when_the_target_of_a_test_is_not_known(self) -> None:
        self.ran("unit", "unit_tests.dir/unit.cpp.gcda")
        self.ran("a_script", "helper.dir/helper.cpp.gcda")

        self.assertEqual(self.runner.targets_for(["unit", "a_script"]), [])
        self.assertEqual(self.runner.targets_for(["a_script", "unit"]), [])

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

    def test_a_run_that_set_nothing_aside_as_test_code_has_no_hint_to_give(self) -> None:
        self.runner.set_aside = set()
        self.assertEqual(self.runner.set_aside_hint(), "")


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

    def test_a_file_that_the_test_executes_is_a_source_once_and_not_again_as_one_only_the_compiler_evaluates(
        self,
    ) -> None:
        self.runner.test_headers = frozenset()
        executed = {self.files["project/include/covered.hpp"]: FileCoverage()}

        sources = self.runner.source_files("unit", executed)

        self.assertEqual(
            [source.relative for source in sources],
            ["include/covered.hpp", "include/twice.hpp", "library/used_by_the_library.hpp"],
        )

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


class NewRunnerTest(unittest.TestCase):
    """What a runner is made with, before it has checked or built anything."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.build_dir = Path(self._tmp.name).resolve() / "build"
        self.build_dir.mkdir()
        (self.build_dir / "CMakeCache.txt").write_text("CMAKE_HOME_DIRECTORY:INTERNAL=/project\n")
        self.runner = Runner(RunOptions(build_dir=self.build_dir), io.StringIO(), io.StringIO())

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_it_has_found_nothing_out_yet(self) -> None:
        starts_as: dict[str, object] = {
            "since": None,
            "killed": set(),
            "results": [],
            "spared": {},
            "engine": Engine.LEXER,
            "checked": False,
            "sites": {},
            "test_targets": {},
            "test_headers": frozenset(),
            "compiled_files": {},
            "units": {},
            "units_built_for": {},
            "compile_time_files": {},
            "set_aside": set(),
            "build_is_mutated": False,
            "warned_that_the_build_runs_code": False,
            "coverage_verified": False,
            "build_jobs": None,
            "eta": None,
            "mutant_started_at": 0.0,
            "mutant_build_seconds": 0.0,
            "mutant_tests_run": 0,
            "build_output": [],
            "compile_time_candidates": {},
            "runtime_lines": {},
        }
        self.assertEqual({name: vars(self.runner)[name] for name in starts_as}, starts_as)

    def test_its_journal_is_in_the_build_folder_and_makes_each_source_it_writes_newer_than_the_last_build(self) -> None:
        journal = self.runner.journal
        clock = self.runner.build_clock
        self.assertEqual(journal.directory, self.build_dir / "mutant_strain-journal")
        self.assertEqual(journal.after_write, clock.make_newer_than_the_build)
        # Until the build tool is known to compare times more finely, a later second is what makes a source newer.
        self.assertEqual((clock.mark, clock.stamp), (self.build_dir / "mutant_strain-journal" / "built", whole_seconds))

    def test_until_it_is_checked_it_has_the_default_configuration_and_no_compile_command(self) -> None:
        self.assertEqual(self.runner.config, Config())
        self.assertIsNone(self.runner.database.command_for(Path("/project/src/a.cpp")))


class CheckTest(unittest.TestCase):
    """The checks a run makes before it builds anything: their order, what they keep, and what a failure says."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.source_dir = Path("/project")
        self.runner.build_dir = Path("/build")
        self.runner.checked = False
        self.journal = self.runner.journal = mock.Mock()
        self.journal.recover.return_value = []
        self.steps = mock.Mock()
        for step in ("show_banner", "check_prerequisites", "check_safety_nets", "check_generator", "check_jobs"):
            setattr(self.runner, step, getattr(self.steps, step))
        self.commands = [mock.sentinel.first_command, mock.sentinel.second_command]
        self.runner.project_commands = lambda: self.commands  # type: ignore[method-assign]
        self.runner.describe_config = lambda: "no settings file; using defaults"  # type: ignore[method-assign]
        self.runner.resolve_engine = lambda: Engine.LEXER  # type: ignore[method-assign]
        self.unusable: tuple[str, str] | None = None
        self.clean = True

    def check(self) -> None:
        with (
            mock.patch(
                "mutant_strain.runner.git.unusable", side_effect=lambda root: self.unusable
            ) as self.git_unusable,
            mock.patch("mutant_strain.runner.git.is_clean", side_effect=lambda root: self.clean) as self.is_clean,
            mock.patch("mutant_strain.runner.load_config", return_value=mock.sentinel.config) as self.load_config,
            mock.patch(
                "mutant_strain.runner.CompilationDatabase.load", return_value=mock.sentinel.database
            ) as self.load_database,
        ):
            self.runner.check()

    def test_a_project_that_is_ready_is_checked_step_by_step_and_then_counts_as_checked(self) -> None:
        self.check()
        self.assertEqual(
            self.console.mock_calls,
            [
                mock.call.heading("Preparing"),
                mock.call.step("working tree is clean"),
                mock.call.step("no settings file; using defaults"),
                mock.call.step("compilation database: 2 project translation units"),
            ],
        )
        self.assertEqual(
            self.steps.mock_calls,
            [
                mock.call.show_banner(),
                mock.call.check_prerequisites(self.commands),
                mock.call.check_safety_nets(self.commands),
                mock.call.check_generator(),
                mock.call.check_jobs(),
            ],
        )
        self.assertIs(self.runner.engine, Engine.LEXER)
        self.assertIs(self.runner.checked, True)

    def test_the_settings_are_read_from_the_sources_and_the_commands_from_the_build_folder(self) -> None:
        self.check()
        self.git_unusable.assert_called_once_with(Path("/project"))
        self.is_clean.assert_called_once_with(Path("/project"))
        self.load_config.assert_called_once_with(Path("/project"))
        self.assertIs(self.runner.config, mock.sentinel.config)
        self.load_database.assert_called_once_with(Path("/build"))
        self.assertIs(self.runner.database, mock.sentinel.database)

    def test_each_file_an_interrupted_run_left_mutated_is_restored_with_a_warning(self) -> None:
        self.journal.recover.return_value = [Path("src/a.cpp"), Path("src/b.cpp")]
        self.check()
        self.assertEqual(
            self.console.warn.call_args_list,
            [
                mock.call("restored src/a.cpp from an interrupted run"),
                mock.call("restored src/b.cpp from an interrupted run"),
            ],
        )

    def test_sources_that_git_cannot_vouch_for_end_the_run_with_the_command_that_puts_it_right(self) -> None:
        self.unusable = ("/project is not a git repository", "git init")
        with self.assertRaises(RunError) as refused:
            self.check()
        self.assertEqual(
            str(refused.exception),
            "/project is not a git repository; mutant_strain checks with git that the working tree is clean before "
            "it edits source files. Run `git init` there first",
        )
        self.is_clean.assert_not_called()
        self.assertIs(self.runner.checked, False)

    def test_changes_that_are_not_committed_end_the_run_before_it_reads_anything(self) -> None:
        self.clean = False
        with self.assertRaises(RunError) as refused:
            self.check()
        self.assertEqual(
            str(refused.exception),
            "mutant_strain needs a clean working tree: commit or stash the changes in /project",
        )
        self.load_config.assert_not_called()
        self.assertIs(self.runner.checked, False)


class PrepareTest(unittest.TestCase):
    """What a run does before its first test: the checks, unless they were made, and the unmutated build."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.options = RunOptions(build_dir=Path("/build"))
        self.runner.build_dir = Path("/build")
        self.runner.source_dir = Path("/project")
        self.runner.checked = True
        self.check = self.runner.check = mock.Mock()  # type: ignore[method-assign]
        self.build = self.runner.build = mock.Mock(return_value=True)  # type: ignore[method-assign]
        for step in ("find_test_targets", "find_test_headers", "load_build_cache"):
            setattr(self.runner, step, mock.Mock())
        self.header, self.source = Path("/project/include/a.hpp"), Path("/project/src/a.cpp")
        self.runner.find_compiled_files = mock.Mock(  # type: ignore[method-assign]
            return_value={"unit_tests": Counter({self.header: 2, self.source: 1}), "interface": Counter()}
        )

    def test_what_each_target_is_compiled_from_is_kept_and_into_how_many_of_its_translation_units(self) -> None:
        self.runner.prepare()
        self.assertEqual(self.runner.units, {"unit_tests": {self.header: 2, self.source: 1}, "interface": {}})
        self.assertEqual(
            self.runner.compiled_files,
            {"unit_tests": frozenset({self.header, self.source}), "interface": frozenset()},
        )

    def test_what_each_target_is_compiled_from_is_read_from_what_the_build_recorded(self) -> None:
        del self.runner.find_compiled_files
        self.runner.other_programs = OtherPrograms({"unit_tests": program("unit_tests")})
        compiled = {Path("/build/CMakeFiles/unit_tests.dir/src/a.cpp.o"): frozenset({self.source, self.header})}
        with (
            mock.patch("mutant_strain.runner.read_cmake_cache", return_value=mock.sentinel.cache) as read,
            mock.patch("mutant_strain.runner.compiled_from", return_value=compiled) as compiled_from,
        ):
            units = self.runner.find_compiled_files()
        read.assert_called_once_with(Path("/build"))
        compiled_from.assert_called_once_with(Path("/build"), mock.sentinel.cache)
        self.assertEqual(units, {"unit_tests": {self.source: 1, self.header: 1}})
        self.assertEqual(self.runner.compiled, compiled)

    def test_a_run_that_was_not_checked_is_checked_first(self) -> None:
        self.runner.checked = False
        self.runner.prepare()
        self.check.assert_called_once_with()

    def test_a_run_that_was_checked_is_not_checked_again(self) -> None:
        self.runner.prepare()
        self.check.assert_not_called()

    def test_the_unmutated_build_is_announced_and_then_said_to_be_up_to_date_with_the_time_it_took(self) -> None:
        self.runner.prepare()
        self.console.status.assert_called_once_with("  building /build…")
        [[step]] = [call.args for call in self.console.step.call_args_list]
        self.assertRegex(step, r"^unmutated build is up to date \(\d+\.\ds\)$")

    def test_a_build_that_fails_before_any_mutation_ends_the_run_with_the_command_to_try(self) -> None:
        self.build.return_value = False
        with self.assertRaises(RunError) as raised:
            self.runner.prepare()
        self.assertEqual(str(raised.exception), "`cmake --build /build` fails before any mutation")

    def test_since_keeps_the_changed_lines_and_says_how_many_there_are_in_how_many_files(self) -> None:
        self.runner.options = RunOptions(build_dir=Path("/build"), since="main")
        changed = {"src/a.cpp": {3, 4}, "src/b.cpp": {9}}
        with mock.patch("mutant_strain.runner.git.changed_lines", return_value=changed) as changed_lines:
            self.runner.prepare()
        changed_lines.assert_called_once_with(Path("/project"), "main")
        self.assertEqual(self.runner.since, changed)
        self.assertEqual(self.console.step.call_args.args, ("--since main: 3 changed lines in 2 files",))


class BuildTimesOfARunTest(unittest.TestCase):
    """What a run knows of the times of its builds before the first of them."""

    def build_times(self, processors: int | None) -> BuildTimes:
        runner = object.__new__(Runner)
        with mock.patch("mutant_strain.runner.os.cpu_count", return_value=processors):
            runner.know_nothing_of_the_build()
        return runner.build_times

    def test_a_build_is_taken_to_compile_a_translation_unit_on_each_processor_at_once(self) -> None:
        times = self.build_times(processors=6)
        self.assertEqual(times.jobs, 6)
        self.assertEqual(times.estimate("src/a.cpp"), 0.0)

    def test_a_system_that_does_not_tell_its_processors_is_taken_to_have_one(self) -> None:
        self.assertEqual(self.build_times(processors=None).jobs, 1)


class GeneratorCheckTest(unittest.TestCase):
    """What a run takes from the generator of the build folder: a warning, a parallel level, and how to read times."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.build_dir = Path("/build")
        self.runner.build_clock = BuildClock(Path("/build/mutant_strain-journal/built"))

    def check(self, cache: dict[str, str], stamp: object = whole_seconds, processors: int | None = 6) -> None:
        with (
            mock.patch("mutant_strain.runner.read_cmake_cache", return_value=cache) as read,
            mock.patch("mutant_strain.runner.stamp_for", return_value=stamp) as stamp_for,
            mock.patch("mutant_strain.runner.os.cpu_count", return_value=processors),
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            self.runner.check_generator()
        read.assert_called_once_with(Path("/build"))
        stamp_for.assert_called_once_with(cache)

    def test_a_ninja_build_gets_no_warning_and_no_parallel_level(self) -> None:
        self.check({"CMAKE_GENERATOR": "Ninja"})
        self.console.warn.assert_not_called()
        self.console.step.assert_not_called()
        self.assertIsNone(self.runner.build_jobs)

    def test_a_make_build_gets_a_warning_and_a_job_for_each_processor(self) -> None:
        cache = {"CMAKE_GENERATOR": "Unix Makefiles"}
        self.check(cache)
        self.console.warn.assert_called_once_with(generator_warning(cache))
        self.console.step.assert_called_once_with("building with --parallel 6")
        self.assertEqual(self.runner.build_jobs, 6)

    def test_the_times_of_sources_are_read_as_the_build_tool_compares_them(self) -> None:
        self.check({"CMAKE_GENERATOR": "Ninja"}, stamp=nanoseconds)
        self.assertIs(self.runner.build_clock.stamp, nanoseconds)


class CheckPrerequisitesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.build_dir = Path("/build")

    def check(self, problems: list[str]) -> None:
        with (
            mock.patch("mutant_strain.runner.prerequisite_problems", return_value=problems) as self.problems,
            mock.patch("mutant_strain.runner.read_cxx_compiler", return_value=mock.sentinel.compiler) as self.compiler,
            mock.patch("mutant_strain.runner.gcov_version_text", return_value="gcov 13.2.0"),
            mock.patch("mutant_strain.runner.version_text", return_value="cmake version 3.28.3") as self.version_text,
        ):
            self.runner.check_prerequisites(mock.sentinel.commands)

    def test_the_build_folder_and_the_tools_on_the_path_are_what_is_checked(self) -> None:
        self.check([])
        self.compiler.assert_called_once_with(Path("/build"))
        self.version_text.assert_called_once_with("cmake")
        self.problems.assert_called_once_with(
            mock.sentinel.commands, mock.sentinel.compiler, "gcov 13.2.0", "cmake version 3.28.3"
        )
        self.console.step.assert_called_once_with("coverage instrumentation is enabled and gcov matches the compiler")

    def test_the_problems_stop_the_run_all_at_once(self) -> None:
        with self.assertRaises(RunError) as refused:
            self.check(["no coverage", "gcov is missing"])
        self.assertEqual(
            str(refused.exception),
            "no coverage\ngcov is missing\nthese prerequisites cannot be ignored; fix the build folder",
        )
        self.console.step.assert_not_called()


class RunnerBuildTest(unittest.TestCase):
    def test_a_build_is_shown_as_the_command_it_runs_and_gets_its_targets_its_jobs_and_its_variables(self) -> None:
        runner = object.__new__(Runner)
        console = runner.console = mock.Mock()
        runner.build_dir = Path.cwd() / "build"
        runner.build_jobs = 3
        runner.build_clock = mock.Mock()
        environ = {"GCOV_PREFIX": "/aside"}

        with mock.patch("mutant_strain.runner.build", return_value=True) as build:
            self.assertTrue(runner.build(["sample_tests", "other_tests"], environ))

        console.build_started.assert_called_once_with(
            "cmake --build build --target sample_tests other_tests --parallel 3"
        )
        build.assert_called_once_with(
            runner.build_dir, ["sample_tests", "other_tests"], runner.keep_build_output, 3, environ
        )
        runner.build_clock.build_finished.assert_called_once_with()


class BuildOrFailTest(unittest.TestCase):
    """A build the run cannot go on without: what it shows while it waits, and how it ends."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.build = self.runner.build = mock.Mock(return_value=True)  # type: ignore[method-assign]

    def build_or_fail(self) -> None:
        with mock.patch("mutant_strain.runner.time.monotonic", side_effect=[100.0, 102.5]):
            self.runner.build_or_fail("building the tests", "tests built", "the tests do not build")

    def test_a_build_that_succeeds_is_a_step_with_the_time_it_took(self) -> None:
        self.build_or_fail()
        self.build.assert_called_once_with()
        self.assertEqual(
            self.console.mock_calls,
            [mock.call.status("  building the tests…"), mock.call.step("tests built (2.5s)")],
        )

    def test_a_build_that_fails_ends_the_run_with_the_reason(self) -> None:
        self.build.return_value = False
        with self.assertRaises(RunError) as raised:
            self.build_or_fail()
        self.assertEqual(str(raised.exception), "the tests do not build")
        self.console.step.assert_not_called()


class BuildFailureTest(unittest.TestCase):
    """Why a mutant does not build: its source is checked for syntax, and then one build makes all its targets."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.database = self.runner.database = mock.Mock()
        self.database.command_for.return_value = None
        self.runner.build_output = ["first line", "second line"]
        self.build = self.runner.build = mock.Mock(return_value=True)  # type: ignore[method-assign]
        self.environ = {"GCOV_PREFIX": "/aside"}

    def failure(self, *targets: str) -> tuple[str, str] | None:
        source = mock.Mock()
        source.path = Path("/project/src/a.cpp")
        planned = PlannedMutant(source, Suppressions(), MUTANT)
        return self.runner.build_failure(planned, targets, "the label", self.environ)

    def test_one_build_makes_all_the_targets_with_the_variables_and_both_steps_are_shown_under_the_label(self) -> None:
        self.assertIsNone(self.failure("unit_tests", "helper"))
        self.database.command_for.assert_called_once_with(Path("/project/src/a.cpp"))
        self.build.assert_called_once_with(("unit_tests", "helper"), self.environ)
        self.assertEqual(
            self.console.status.call_args_list,
            [mock.call("the label  checking syntax…"), mock.call("the label  building…")],
        )

    def test_a_target_that_does_not_build_is_a_failed_build_with_the_lines_the_build_printed(self) -> None:
        self.build.return_value = False
        self.assertEqual(self.failure("unit_tests"), ("build failed", "first line\nsecond line"))

    def test_a_source_with_a_syntax_error_is_rejected_with_the_error_and_not_built(self) -> None:
        command = self.database.command_for.return_value = mock.Mock()
        command.syntax_errors.return_value = "a.cpp:3:1: error: expected ‘;’"
        self.assertEqual(self.failure("unit_tests"), ("rejected by -fsyntax-only", "a.cpp:3:1: error: expected ‘;’"))
        self.build.assert_not_called()


class TestHeadersTest(unittest.TestCase):
    def test_they_are_beside_the_sources_of_the_test_programs_but_not_in_the_top_folder_of_the_project(self) -> None:
        runner = object.__new__(Runner)
        runner.source_dir = Path("/project")
        sources = {name: Path("/project") / file for name, file in (("unit", "unit.cpp"), ("more", "tests/more.cpp"))}
        targets = {name: Target(name, frozenset({source})) for name, source in sources.items()}
        runner.test_targets = {"runs_unit": targets["unit"], "runs_more": targets["more"]}
        runner.other_programs = OtherPrograms(targets)
        runner.compiled_files = {
            "unit": frozenset({sources["unit"], Path("/project/checks.hpp")}),
            "more": frozenset({sources["more"], Path("/project/tests/helpers.hpp")}),
        }

        self.assertEqual(runner.find_test_headers(), frozenset({Path("/project/tests/helpers.hpp")}))


class ReadSourceTest(unittest.TestCase):
    def test_bytes_that_are_not_utf8_are_kept_so_that_the_source_can_be_written_back_as_it_was(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "latin1.cpp"
            path.write_bytes(b"// caf\xe9\n")
            text = Runner.read_source(path)
        self.assertEqual(text.encode("utf-8", "surrogateescape"), b"// caf\xe9\n")


class CoverageDataTest(unittest.TestCase):
    """A run needs the coverage data of a project source from the first test that passes."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        self.runner.source_dir = Path("/project")
        self.runner.build_dir = Path("/project/build")
        self.runner.coverage_verified = False
        c_source = CompileCommand(Path("/project/build"), Path("/project/src/a.c"), ("gcc", "-c", "a.c"))
        self.runner.database = CompilationDatabase([c_source])

    def test_data_for_a_project_source_is_said_to_be_written_and_is_not_asked_of_the_next_test(self) -> None:
        self.runner.verify_coverage_data("unit", {Path("/project/src/a.c"): FileCoverage()})
        self.runner.verify_coverage_data("a_script", {})
        self.console.step.assert_called_once_with("the tests write coverage data for project sources")

    def test_a_test_that_wrote_none_for_a_project_source_ends_the_run_with_the_flags_to_set(self) -> None:
        elsewhere = {Path("/usr/include/stdio.h"): FileCoverage(), Path("/project/build/generated.c"): FileCoverage()}
        with self.assertRaises(RunError) as raised:
            self.runner.verify_coverage_data("unit", elsewhere)
        message = str(raised.exception)
        self.assertTrue(message.startswith("test unit passed but no coverage data was written for any "), message)
        self.assertIn(" as well as CMAKE_C_FLAGS: ", message)
        self.console.step.assert_not_called()


class ActionItemsShownTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.console = self.runner.console = mock.Mock()
        # The test was spared a mutant, so that it kills nothing is no finding, and every item is a survivor.
        self.runner.spared = Counter({"unit": 1})
        self.survivors = [
            CombinedResult(
                replace(MUTANT, line=line), MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, None, (), ("unit",)
            )
            for line in range(1, 13)
        ]

    def shown(self, show_all: bool) -> list[str]:
        self.runner.options = RunOptions(build_dir=Path("/build"), show_all=show_all)
        self.runner.show_action_items(self.survivors)
        return [line for [line] in (call.args for call in self.console.line.call_args_list)]

    def test_the_first_ten_are_shown_under_a_heading_and_numbered_from_one(self) -> None:
        lines = self.shown(show_all=False)
        self.console.heading.assert_called_once_with("Action items")
        self.assertEqual(
            [line.partition(" `")[0] for line in lines], [f"  {number}. src/a.cpp:{number}" for number in range(1, 11)]
        )

    def test_all_of_them_are_shown_when_that_is_asked_for(self) -> None:
        self.assertEqual(len(self.shown(show_all=True)), 12)

    def test_a_run_without_any_shows_no_heading(self) -> None:
        self.survivors = []
        self.assertEqual(self.shown(show_all=False), [])
        self.console.heading.assert_not_called()


class TestSummaryTest(unittest.TestCase):
    def test_the_line_of_a_test_is_bold_and_has_no_score_when_the_test_was_not_given_every_mutant(self) -> None:
        runner = object.__new__(Runner)
        console = runner.console = mock.Mock()
        console.paint.return_value = "the painted line"
        runner.spared = Counter({"slow": 2})
        results = [MutantResult(MUTANT, "slow", MutantState.KILLED, None, None)]

        runner.show_test_summary("slow", results, 8)

        [[line, style]] = [call.args for call in console.paint.call_args_list]
        self.assertEqual(
            line,
            "slow       score n/a (2 skipped: killed by an earlier test)   killed 1  sanitizer 0  timeout 0  survived 0",
        )
        self.assertEqual(style, BOLD)
        console.line.assert_called_once_with("  the painted line")


class SummaryShownTest(unittest.TestCase):
    """The summary that ends a run: what became of the mutants, the score, and where the reports are."""

    def setUp(self) -> None:
        self.out = io.StringIO()
        self.runner = object.__new__(Runner)
        self.runner.console = Console(self.out, io.StringIO(), UiMode.AUTO)
        self.runner.options = RunOptions(build_dir=Path("/build"), report_dir=Path("report"), threshold=50.0)
        self.runner.since = None
        self.runner.compile_time_notes = lambda: ["2 lines are only evaluated by the compiler"]  # type: ignore[method-assign]
        self.outside = [
            CombinedResult(
                replace(MUTANT, line=5), MutantState.SURVIVED, SurvivorKind.NOT_REACHED, None, (), ("unit",)
            ),
            CombinedResult(replace(MUTANT, line=6), MutantState.KILLED, None, None, ("unit",), ("unit",)),
            CombinedResult(replace(MUTANT, line=7), MutantState.KILLED, None, None, ("unit",), ("unit",)),
            CombinedResult(replace(MUTANT, line=8), MutantState.COMPILE_ERROR, None, None, (), ("unit",)),
        ]
        self.in_assertions = [
            CombinedResult(MUTANT, MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, None, (), ("unit",), "MY_ASSERT"),
            CombinedResult(replace(MUTANT, line=4), MutantState.KILLED, None, None, ("unit",), ("unit",), "MY_ASSERT"),
        ]

    def shown(self, combined: list[CombinedResult], score: float | None) -> list[str]:
        self.runner.show_summary(combined, score)
        return self.out.getvalue().splitlines()

    def test_the_states_the_score_with_its_threshold_and_the_reports_are_shown(self) -> None:
        self.assertEqual(
            self.shown(self.outside, 2 / 3),
            [
                "",
                "▸ Summary",
                "  mutants   4   killed 2  survived 1  compile_error 1",
                "  2 lines are only evaluated by the compiler",
                "  mutation score 66.7%   ✓ meets --threshold 50%",
                "  html      report/index.html",
                "  markdown  report/summary.md",
                "  report    report/report.json",
                "  events    report/events.jsonl",
            ],
        )

    def test_the_score_without_the_mutants_in_assertions_follows_the_score(self) -> None:
        lines = self.shown([*self.in_assertions, *self.outside], 0.6)
        self.assertEqual(
            lines[4:6],
            [
                "  mutation score 60.0%   ✓ meets --threshold 50%",
                "  66.7% without the 2 mutants in assertion macros, 1 of which survived",
            ],
        )
        self.assertEqual(lines[6], "  html      report/index.html")

    def test_in_color_each_part_has_its_style(self) -> None:
        self.runner.console.color = True
        lines = self.shown([*self.in_assertions, *self.outside], 0.6)
        self.assertEqual(
            lines[2:6],
            [
                f"  {DIM}mutants {RESET}  6   {GREEN}killed 3{RESET}  {BOLD}{RED}survived 2{RESET}  "
                f"{DIM}compile_error 1{RESET}",
                f"  {YELLOW}2 lines are only evaluated by the compiler{RESET}",
                f"  {BOLD}mutation score{RESET} {BOLD}{YELLOW}60.0%{RESET}   {DIM}✓ meets --threshold 50%{RESET}",
                f"  {DIM}66.7% without the 2 mutants in assertion macros, 1 of which survived{RESET}",
            ],
        )

    def test_in_color_the_reason_for_no_mutants_stands_out(self) -> None:
        self.runner.console.color = True
        self.assertEqual(self.shown([], None)[3], f"  {BOLD}{YELLOW}No mutants were generated.{RESET}")

    def test_a_run_without_mutants_says_why_and_has_no_score(self) -> None:
        self.assertEqual(
            self.shown([], None)[2:5],
            ["  mutants   none", "  No mutants were generated.", "  2 lines are only evaluated by the compiler"],
        )
        self.assertIn("  mutation score n/a", self.out.getvalue().splitlines())


class RequireMutantsTest(unittest.TestCase):
    """Without --since, a run that mutated nothing must not pass."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.runner.options = RunOptions(build_dir=Path("/build"))
        self.runner.set_aside = set()
        self.notes = self.runner.compile_time_notes = mock.Mock(return_value=[])  # type: ignore[method-assign]

    def message(self) -> str:
        with self.assertRaises(RunError) as raised:
            self.runner.require_mutants([])
        return str(raised.exception)

    def test_it_fails_and_says_what_to_check(self) -> None:
        self.assertEqual(
            self.message(),
            "no mutant was generated for any test, so nothing was mutation tested; check that the tests pass, that "
            f"the build writes coverage data and that {CONFIG_FILE} does not exclude every source",
        )

    def test_each_note_about_what_only_the_compiler_evaluates_is_a_sentence_after_that(self) -> None:
        self.notes.return_value = ["the first note", "the second note"]
        self.assertTrue(self.message().endswith(" every source. the first note. the second note"), self.message())


class BundledCodeTest(unittest.TestCase):
    """The warning about mutants in code that, by the name of its folder, the project only bundles."""

    def setUp(self) -> None:
        self.runner = object.__new__(Runner)
        self.runner.config = Config()
        self.console = mock.Mock()
        self.runner.console = self.console
        self.runner.bundled_folders = set()

    def warn_about(self, *files: str) -> list[str]:
        self.console.warn.reset_mock()
        self.runner.warn_about_bundled_code([replace(MUTANT, file=file) for file in files])
        return [call.args[0] for call in self.console.warn.call_args_list]

    def test_each_folder_gets_a_warning_with_its_share_of_the_mutants(self) -> None:
        warnings = self.warn_about("src/a.cpp", "third_party/b.cpp", "third_party/c/d.h", "tests/gtest/gtest.cc")

        self.assertEqual(len(warnings), 2)
        self.assertIn("2 of 4 mutants are in third_party,", warnings[0])
        self.assertIn("1 of 4 mutants is in tests/gtest,", warnings[1])

    def test_a_folder_is_warned_about_once_in_a_run_however_many_tests_execute_it(self) -> None:
        self.assertEqual(len(self.warn_about("third_party/b.cpp")), 1)
        again = self.warn_about("third_party/b.cpp", "vendor/c.cpp")

        self.assertEqual(len(again), 1)
        self.assertIn("1 of 2 mutants is in vendor,", again[0])

    def test_a_file_named_as_the_projects_own_is_not_counted(self) -> None:
        self.runner.config = Config(not_vendored=("contrib/**",))

        warnings = self.warn_about("contrib/a.cpp", "vendor/b.cpp")

        self.assertEqual(len(warnings), 1)
        self.assertIn("1 of 2 mutants is in vendor,", warnings[0])

    def test_a_project_of_its_own_code_gets_no_warning(self) -> None:
        self.assertEqual(self.warn_about("src/a.cpp", "include/a.hpp"), [])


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

    def test_before_any_build_is_timed_the_mutants_that_rebuild_the_most_translation_units_come_last(self) -> None:
        # In path order `include/` would come first: the header that every translation unit includes.
        header = covered(Mutant("include/a.hpp", 1, 5, 4, "aor", "+", "-"), 0.1, units=20)
        ordered = order_mutants([header, *self.planned], Order.COST, BuildTimes(jobs=4))
        self.assertEqual(ordered, [self.leaf, self.other, self.central, header])

    def test_a_timed_build_of_a_header_tells_what_the_translation_units_of_the_others_cost(self) -> None:
        header = covered(Mutant("include/a.hpp", 1, 5, 4, "aor", "+", "-"), 0.1, units=3)
        builds = BuildTimes()
        builds.observe("src/b.cpp", 2.0)
        # The header builds in 6s and its test takes 0.1s; the slowest mutant of a.cpp builds in 2s and tests 11.5s.
        ordered = order_mutants([header, *self.planned], Order.COST, builds)
        self.assertEqual(ordered, [self.leaf, self.other, header, self.central])

    def test_cost_order_runs_a_cheap_mutant_of_a_less_effective_class_first(self) -> None:
        cheap = covered(Mutant("src/b.cpp", 3, 5, 20, "aor", "+", "-"), 0.1)
        ordered = order_mutants([*self.planned, cheap], Order.COST, BuildTimes())
        self.assertEqual(ordered, [cheap, self.leaf, self.other, self.central])

    def test_effectiveness_order_runs_the_most_effective_classes_first_and_the_cheapest_first_within_a_rank(
        self,
    ) -> None:
        cheap = covered(Mutant("src/b.cpp", 3, 5, 20, "aor", "+", "-"), 0.1)
        ordered = order_mutants([*self.planned, cheap], Order.EFFECTIVENESS, BuildTimes())
        # `ror` and `lcr` rank above `aor`, whose cheapest mutant comes first by cost.
        self.assertEqual(ordered, [self.leaf, self.other, cheap, self.central])

    def test_source_order_keeps_file_and_offset_order(self) -> None:
        ordered = order_mutants([self.other, self.leaf, self.central], Order.SOURCE, BuildTimes())
        self.assertEqual(ordered, [self.central, self.leaf, self.other])


if __name__ == "__main__":
    unittest.main()
