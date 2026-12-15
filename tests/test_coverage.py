import tempfile
import threading
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from mutant_strain.coverage import (
    FileCoverage,
    FunctionRange,
    GcovCoverage,
    LineCoverage,
    data_files_below,
    llvm_gcov_report,
    merge_gcov_json,
    written_below,
)

GCOV_JSON = {
    "format_version": "2",
    "current_working_directory": "/work/build",
    "data_file": "CMakeFiles/lib.dir/src/math.cpp.gcda",
    "files": [
        {
            "file": "/work/src/math.cpp",
            "functions": [
                {"name": "_Z3absi", "demangled_name": "abs(int)", "start_line": 3, "end_line": 6, "execution_count": 2},
                {
                    "name": "_Z4zeroi",
                    "demangled_name": "zero(int)",
                    "start_line": 8,
                    "end_line": 8,
                    "execution_count": 0,
                },
            ],
            "lines": [
                {"line_number": 3, "count": 2, "branches": []},
                {
                    "line_number": 4,
                    "count": 2,
                    "branches": [
                        {"count": 2, "fallthrough": True, "throw": False},
                        {"count": 0, "fallthrough": False, "throw": False},
                        {"count": 0, "fallthrough": False, "throw": True},
                    ],
                },
                {"line_number": 8, "count": 0, "branches": []},
            ],
        },
        {"file": "../include/math.hpp", "functions": [], "lines": [{"line_number": 2, "count": 1, "branches": []}]},
    ],
}

LLVM_GCOV_INTERMEDIATE = """file:/work/src/math.cpp
function:3,2,abs(int)
function:8,0,clamp(int, int)
lcount:3,2
lcount:4,2
branch:4,taken
branch:4,nottaken
lcount:5,0
branch:5,notexec
branch:5,notexec
lcount:6,2
lcount:8,0
lcount:9,0
file:../include/math.hpp
lcount:2,1
"""


class MergeGcovJsonTest(unittest.TestCase):
    def test_lines_branches_and_functions_are_collected(self) -> None:
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, GCOV_JSON)

        math = coverage[Path("/work/src/math.cpp")]
        self.assertEqual(math.executed_lines(), {3, 4})
        self.assertEqual(math.lines[4], LineCoverage(count=2, branches=2, branches_taken=1))
        self.assertEqual(math.function_at(4), "abs(int)")
        self.assertIsNone(math.function_at(20))

    def test_relative_paths_are_resolved_against_the_gcov_working_directory(self) -> None:
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, GCOV_JSON)
        self.assertIn(Path("/work/include/math.hpp"), coverage)

    def test_counts_from_several_translation_units_are_summed(self) -> None:
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, GCOV_JSON)
        merge_gcov_json(coverage, GCOV_JSON)
        math = coverage[Path("/work/src/math.cpp")]
        self.assertEqual(math.lines[4], LineCoverage(count=4, branches=2, branches_taken=1))
        self.assertEqual(len(math.functions), 2)

    def test_each_function_is_kept_once_in_the_order_the_reports_first_name_it(self) -> None:
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, GCOV_JSON)
        twice = {"name": "_Z4lasti", "start_line": 10, "end_line": 12}
        again = {"name": "_Z3absi", "demangled_name": "abs(int)", "start_line": 3, "end_line": 6}
        merge_gcov_json(coverage, report_of("/work/src/math.cpp", [twice, again, twice]))
        self.assertEqual(
            coverage[Path("/work/src/math.cpp")].functions,
            [FunctionRange("abs(int)", 3, 6), FunctionRange("zero(int)", 8, 8), FunctionRange("_Z4lasti", 10, 12)],
        )

    def test_a_file_that_gcov_names_without_lines_or_functions_is_covered_nowhere(self) -> None:
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, {"files": [{"file": "/work/src/empty.cpp"}]})
        self.assertEqual(coverage, {Path("/work/src/empty.cpp"): FileCoverage({}, [])})

    def test_functions_of_the_same_name_on_other_lines_are_different_functions(self) -> None:
        coverage: dict[Path, FileCoverage] = {}
        overloads = [{"name": "f", "start_line": 1, "end_line": 2}, {"name": "f", "start_line": 1, "end_line": 3}]
        merge_gcov_json(coverage, report_of("/work/src/math.cpp", overloads))
        self.assertEqual(
            coverage[Path("/work/src/math.cpp")].functions, [FunctionRange("f", 1, 2), FunctionRange("f", 1, 3)]
        )


def report_of(source: str, functions: Sequence[dict[str, Any]] = (), count: int = 1) -> dict[str, Any]:
    """What gcov reports of a data file whose object was compiled from `source` alone, with one line run `count` times."""
    lines = [{"line_number": 1, "count": count, "branches": []}]
    return {
        "current_working_directory": "/work/build",
        "files": [{"file": source, "functions": [*functions], "lines": lines}],
    }


def function_named(name: str) -> dict[str, Any]:
    return {"name": name, "start_line": 1, "end_line": 1}


def branch(count: int, throw: bool = False) -> dict[str, Any]:
    return {"count": count, "fallthrough": False, "throw": throw}


class TakenBothWaysTest(unittest.TestCase):
    """The branches of a line that ran both ways. A sanitizer's check is a branch too, with a side that never runs."""

    def line_with(self, *branches: dict[str, Any]) -> LineCoverage:
        report = report_of("/work/src/math.cpp")
        report["files"][0]["lines"][0]["branches"] = [*branches]
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, report)
        return coverage[Path("/work/src/math.cpp")].lines[1]

    def test_a_branch_whose_two_sides_ran_is_taken_both_ways(self) -> None:
        self.assertEqual(self.line_with(branch(3), branch(2)), LineCoverage(1, 2, 2, both_ways=1))

    def test_a_branch_with_a_side_that_never_ran_is_not(self) -> None:
        self.assertEqual(self.line_with(branch(3), branch(0)), LineCoverage(1, 2, 1, both_ways=0))
        self.assertEqual(self.line_with(branch(0), branch(3)), LineCoverage(1, 2, 1, both_ways=0))

    def test_each_branch_of_a_line_is_looked_at_by_itself(self) -> None:
        branches = [branch(3), branch(0), branch(1), branch(1), branch(0), branch(0), branch(2), branch(5)]
        self.assertEqual(self.line_with(*branches), LineCoverage(1, 8, 5, both_ways=2))

    def test_a_line_without_branches_has_none_taken_both_ways(self) -> None:
        self.assertEqual(self.line_with(), LineCoverage(1, 0, 0, both_ways=0))

    def test_the_return_from_a_call_and_its_exception_are_no_branch_of_the_code(self) -> None:
        self.assertEqual(self.line_with(branch(5), branch(1, throw=True)), LineCoverage(1, 1, 1, both_ways=0))
        self.assertEqual(self.line_with(branch(1, throw=True), branch(5)), LineCoverage(1, 1, 1, both_ways=0))

    def test_the_branch_after_a_call_that_may_throw_is_still_read_with_its_other_side(self) -> None:
        branches = [branch(5), branch(0, throw=True), branch(2), branch(3)]
        self.assertEqual(self.line_with(*branches), LineCoverage(1, 3, 3, both_ways=1))

    def test_the_return_from_a_call_is_not_read_as_a_side_of_the_branch_after_it(self) -> None:
        sides = [branch(5), branch(0, throw=True), branch(2), branch(0)]
        self.assertEqual(self.line_with(*sides), LineCoverage(1, 3, 2, both_ways=0))

    def test_a_line_that_gcov_lists_no_branches_for_has_none(self) -> None:
        report = report_of("/work/src/math.cpp")
        del report["files"][0]["lines"][0]["branches"]
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, report)
        self.assertEqual(coverage[Path("/work/src/math.cpp")].lines[1], LineCoverage(1, 0, 0, both_ways=0))

    def test_a_last_branch_without_another_side_is_not_taken_both_ways(self) -> None:
        self.assertEqual(self.line_with(branch(3), branch(2), branch(4)), LineCoverage(1, 3, 3, both_ways=1))

    def test_llvm_names_the_sides_of_a_branch_one_after_the_other(self) -> None:
        text = (
            "file:/work/src/math.cpp\nlcount:1,4\nbranch:1,taken\nbranch:1,nottaken\nbranch:1,taken\nbranch:1,taken\n"
        )
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, llvm_gcov_report(text, Path("/work/build")))
        self.assertEqual(coverage[Path("/work/src/math.cpp")].lines[1], LineCoverage(4, 4, 3, both_ways=1))

    def test_what_one_translation_unit_saw_both_ways_counts_for_the_line(self) -> None:
        seen_once = LineCoverage(count=2, branches=4, branches_taken=3, both_ways=1)
        seen_twice = LineCoverage(count=3, branches=4, branches_taken=4, both_ways=2)
        merged = LineCoverage(count=5, branches=4, branches_taken=4, both_ways=2)
        self.assertEqual(seen_once.merged(seen_twice), merged)
        self.assertEqual(seen_twice.merged(seen_once), merged)


class CollectTest(unittest.TestCase):
    """Collecting runs gcov on every data file a test wrote, several at once, and merges what they report in the
    order of the files."""

    FIRST = Path("/work/build/a.gcda")
    SECOND = Path("/work/build/b.gcda")
    SOURCE = Path("/work/src/math.cpp")

    def collected(self, data_files: list[Path], reports: Callable[[Path], list[Any]]) -> dict[Path, FileCoverage]:
        coverage = GcovCoverage(Path("/work/build"))
        with (
            mock.patch.object(coverage, "data_files", return_value=data_files),
            mock.patch.object(coverage, "reports", side_effect=reports),
        ):
            return coverage.collect()

    def test_the_data_files_are_read_at_the_same_time(self) -> None:
        # Each reader waits here for the other: read one after the other, the first would wait until the time is up.
        both_are_reading = threading.Barrier(2, timeout=10)

        def reports(data_file: Path) -> list[Any]:
            both_are_reading.wait()
            return [report_of(str(self.SOURCE))]

        coverage = self.collected([self.FIRST, self.SECOND], reports)
        self.assertEqual(coverage, {self.SOURCE: FileCoverage({1: LineCoverage(2, 0, 0)}, [])})

    def test_the_reports_are_merged_in_the_order_of_the_data_files_whichever_is_read_first(self) -> None:
        second_is_read = threading.Event()

        def reports(data_file: Path) -> list[Any]:
            if data_file == self.FIRST:
                second_is_read.wait(timeout=10)
            else:
                second_is_read.set()
            return [report_of(str(self.SOURCE), [function_named(data_file.name)])]

        coverage = self.collected([self.FIRST, self.SECOND], reports)
        self.assertEqual(
            coverage[self.SOURCE].functions, [FunctionRange("a.gcda", 1, 1), FunctionRange("b.gcda", 1, 1)]
        )

    def test_every_report_of_a_data_file_is_merged(self) -> None:
        coverage = self.collected(
            [self.FIRST], lambda data_file: [report_of(str(self.SOURCE), count=2), report_of("/work/src/other.cpp")]
        )
        self.assertEqual(
            coverage,
            {
                self.SOURCE: FileCoverage({1: LineCoverage(2, 0, 0)}, []),
                Path("/work/src/other.cpp"): FileCoverage({1: LineCoverage(1, 0, 0)}, []),
            },
        )

    def test_a_test_that_wrote_no_data_file_covers_nothing(self) -> None:
        self.assertEqual(self.collected([], lambda data_file: self.fail(f"read {data_file}")), {})


class LlvmGcovReportTest(unittest.TestCase):
    def test_lines_and_branches_are_collected(self) -> None:
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, llvm_gcov_report(LLVM_GCOV_INTERMEDIATE, Path("/work/build")))

        math = coverage[Path("/work/src/math.cpp")]
        self.assertEqual(math.executed_lines(), {3, 4, 6})
        self.assertEqual(math.lines[4], LineCoverage(count=2, branches=2, branches_taken=1))
        self.assertEqual(math.lines[5], LineCoverage(count=0, branches=2, branches_taken=0))

    def test_a_function_ends_at_its_last_line_before_the_next_function(self) -> None:
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, llvm_gcov_report(LLVM_GCOV_INTERMEDIATE, Path("/work/build")))

        math = coverage[Path("/work/src/math.cpp")]
        self.assertEqual(math.functions, [FunctionRange("abs(int)", 3, 6), FunctionRange("clamp(int, int)", 8, 9)])
        self.assertIsNone(math.function_at(7))

    def test_relative_paths_are_resolved_against_the_given_working_directory(self) -> None:
        coverage: dict[Path, FileCoverage] = {}
        merge_gcov_json(coverage, llvm_gcov_report(LLVM_GCOV_INTERMEDIATE, Path("/work/build")))
        self.assertEqual(coverage[Path("/work/include/math.hpp")].executed_lines(), {2})


class DataWrittenElsewhereTest(unittest.TestCase):
    """Coverage data that instrumented code writes below a folder of its own, not beside its object files."""

    def test_the_runtime_of_gcov_is_told_the_folder_and_to_keep_the_whole_path_below_it(self) -> None:
        self.assertEqual(written_below(Path("/work/aside")), {"GCOV_PREFIX": "/work/aside", "GCOV_PREFIX_STRIP": "0"})

    def test_a_data_file_below_the_folder_is_named_by_the_path_it_would_have_had_beside_its_object(self) -> None:
        with tempfile.TemporaryDirectory() as aside:
            folder = Path(aside).resolve()
            objects = Path(*Path("/work/build/CMakeFiles/lib.dir/src").parts[1:])
            (folder / objects).mkdir(parents=True)
            for name in ("math.cpp.gcda", "abs.cpp.gcda", "math.cpp.gcno"):
                (folder / objects / name).write_bytes(b"")
            self.assertEqual(
                data_files_below(folder),
                [
                    Path("/work/build/CMakeFiles/lib.dir/src/abs.cpp.gcda"),
                    Path("/work/build/CMakeFiles/lib.dir/src/math.cpp.gcda"),
                ],
            )

    def test_a_folder_that_nothing_wrote_below_holds_no_data_file(self) -> None:
        with tempfile.TemporaryDirectory() as aside:
            self.assertEqual(data_files_below(Path(aside)), [])


if __name__ == "__main__":
    unittest.main()
