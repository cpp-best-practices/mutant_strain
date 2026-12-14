import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from tests.tools import load_tool

mutation_verdict = load_tool("mutation_verdict")

# What `mutmut results --all true` prints: every mutant of every module, with what became of it.
RESULTS = """\
    mutant_strain.report.x_format_score__mutmut_1: killed
    mutant_strain.report.x_format_score__mutmut_2: survived
    mutant_strain.report.x_format_score__mutmut_3: timeout
    mutant_strain.report.x_summary_line__mutmut_1: not checked
    mutant_strain.runner.xǁRunnerǁspare__mutmut_1: no tests
    mutant_strain.runner.xǁRunnerǁspare__mutmut_2: check was interrupted by user
    mutant_strain.runner.xǁRunnerǁspare__mutmut_3: suspicious
    mutant_strain.console.x_plural__mutmut_1: survived
"""
CHANGED = ["mutant_strain.report.x_format_score__mutmut_*", "mutant_strain.report.x_summary_line__mutmut_*"]
RUNNER = ["mutant_strain.runner.xǁRunnerǁspare__mutmut_*"]


class VerdictsTest(unittest.TestCase):
    def test_only_the_mutants_the_patterns_name_are_read(self) -> None:
        self.assertEqual(
            mutation_verdict.verdicts(RESULTS, CHANGED),
            {
                "mutant_strain.report.x_format_score__mutmut_1": "killed",
                "mutant_strain.report.x_format_score__mutmut_2": "survived",
                "mutant_strain.report.x_format_score__mutmut_3": "timeout",
                "mutant_strain.report.x_summary_line__mutmut_1": "not checked",
            },
        )

    def test_lines_that_are_no_result_are_passed_over(self) -> None:
        self.assertEqual(
            mutation_verdict.verdicts("\nmutmut: done\n" + RESULTS, RUNNER).keys(),
            {
                "mutant_strain.runner.xǁRunnerǁspare__mutmut_1",
                "mutant_strain.runner.xǁRunnerǁspare__mutmut_2",
                "mutant_strain.runner.xǁRunnerǁspare__mutmut_3",
            },
        )


class UndetectedTest(unittest.TestCase):
    def test_a_mutant_that_was_killed_or_ran_out_of_time_was_detected(self) -> None:
        self.assertEqual(mutation_verdict.undetected({"a": "killed", "b": "timeout", "c": "caught by type check"}), [])

    def test_a_mutant_the_run_did_not_reach_is_not_judged(self) -> None:
        self.assertEqual(mutation_verdict.undetected({"a": "not checked", "b": "check was interrupted by user"}), [])

    def test_a_mutant_that_survived_or_that_no_test_runs_is_undetected_and_so_is_one_mutmut_cannot_place(self) -> None:
        verdicts = {"a": "survived", "b": "killed", "c": "no tests", "d": "suspicious", "e": "segfault"}
        self.assertEqual(mutation_verdict.undetected(verdicts), ["a", "c", "d", "e"])


class MainTest(unittest.TestCase):
    def run_tool(self, results: str, patterns: list[str]) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as folder:
            listed = Path(folder) / "patterns.txt"
            listed.write_text("".join(f"{pattern}\n" for pattern in patterns), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = mutation_verdict.main([str(listed)], io.StringIO(results))
        return status, out.getvalue()

    def test_a_surviving_mutant_fails_and_is_listed_with_what_to_do_about_it(self) -> None:
        status, report = self.run_tool(RESULTS, CHANGED)
        self.assertEqual(status, 1)
        self.assertIn("3 of 4 mutants of the changed functions were checked", report)
        self.assertIn("mutant_strain.report.x_format_score__mutmut_2: survived", report)
        self.assertNotIn("mutant_strain.console.x_plural__mutmut_1", report)
        self.assertIn("# pragma: no mutate", report)

    def test_no_survivor_among_the_mutants_that_were_checked_passes(self) -> None:
        results = RESULTS.replace("mutmut_2: survived", "mutmut_2: killed")
        status, report = self.run_tool(results, CHANGED)
        self.assertEqual(status, 0)
        self.assertIn("3 of 4 mutants of the changed functions were checked", report)
        self.assertIn("none survived", report)

    def test_a_run_that_checked_none_of_the_mutants_fails_because_it_tested_nothing(self) -> None:
        status, report = self.run_tool(RESULTS, ["mutant_strain.report.x_summary_line__mutmut_*"])
        self.assertEqual(status, 1)
        self.assertIn("0 of 1 mutant of the changed functions was checked", report)

    def test_changed_functions_that_hold_nothing_to_mutate_pass(self) -> None:
        status, report = self.run_tool(RESULTS, ["mutant_strain.version.x_version__mutmut_*"])
        self.assertEqual(status, 0)
        self.assertIn("nothing to mutate", report)


if __name__ == "__main__":
    unittest.main()
