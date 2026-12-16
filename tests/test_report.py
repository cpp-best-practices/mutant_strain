import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from mutant_strain.mutators import Mutant
from mutant_strain.html_report import html_report
from mutant_strain.report import (
    NOT_REACHED_HINT,
    EventLog,
    FileScore,
    action_items,
    assertion_note,
    compiler_warning,
    file_scores,
    hint,
    markdown_summary,
    mutation_testing_elements,
    source_excerpt,
    summary_line,
)
from mutant_strain.results import CombinedResult, MutantResult, MutantState, SurvivorKind, combine

LESS = Mutant(file="src/math.cpp", line=4, column=9, offset=30, operator="ror", original="<", replacement="<=")
PLUS = Mutant(file="src/math.cpp", line=9, column=12, offset=90, operator="aor", original="+", replacement="-")
AND = Mutant(file="src/math.cpp", line=13, column=7, offset=140, operator="lcr", original="&&", replacement="||")


def result(
    mutant: Mutant,
    test: str,
    state: MutantState,
    survivor: SurvivorKind | None = None,
    function: str | None = "abs(int)",
    assertion: str | None = None,
) -> MutantResult:
    return MutantResult(mutant, test, state, survivor, function, assertion)


class CombineTest(unittest.TestCase):
    def test_strongest_state_wins_across_tests(self) -> None:
        combined = combine(
            [
                result(LESS, "a", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED),
                result(LESS, "b", MutantState.KILLED),
                result(PLUS, "a", MutantState.SURVIVED, SurvivorKind.NOT_REACHED),
                result(PLUS, "b", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED),
            ]
        )
        self.assertEqual(
            [(entry.mutant, entry.state) for entry in combined],
            [(LESS, MutantState.KILLED), (PLUS, MutantState.SURVIVED)],
        )
        self.assertEqual(combined[0].killed_by, ("b",))
        self.assertEqual(combined[0].covered_by, ("a", "b"))
        self.assertIs(combined[1].survivor, SurvivorKind.NOT_DETECTED)

    def test_a_test_that_times_out_detects_what_another_test_lets_survive(self) -> None:
        # The strength of a state is its place among the states, not the order of the names.
        [entry] = combine(
            [
                result(LESS, "a", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED),
                result(LESS, "b", MutantState.TIMEOUT),
            ]
        )
        self.assertEqual((entry.state, entry.survivor, entry.killed_by), (MutantState.TIMEOUT, None, ("b",)))

    def test_a_mutant_keeps_the_assertion_it_lies_in(self) -> None:
        combined = combine(
            [
                result(LESS, "a", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, assertion="MY_ASSERT"),
                result(LESS, "b", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, assertion="MY_ASSERT"),
                result(PLUS, "a", MutantState.KILLED),
            ]
        )
        self.assertEqual([entry.assertion for entry in combined], ["MY_ASSERT", None])


class AssertionSurvivorTest(unittest.TestCase):
    """What the reports say of a mutant in the call of an assertion macro, and the score without such mutants."""

    def setUp(self) -> None:
        self.combined = combine(
            [
                result(LESS, "t", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, assertion="MY_ASSERT"),
                result(PLUS, "t", MutantState.KILLED, assertion="MY_ASSERT"),
                result(AND, "t", MutantState.SURVIVED, SurvivorKind.NOT_REACHED),
                result(OTHER, "t", MutantState.KILLED),
                result(replace(OTHER, replacement=">"), "t", MutantState.KILLED),
            ]
        )
        self.in_assertion = self.combined[0]

    def test_the_warning_names_the_assertion_after_the_kind_of_survivor(self) -> None:
        warning = compiler_warning(self.in_assertion, Path("/project"))
        self.assertEqual(
            warning, "/project/src/math.cpp:4:9: warning: survived [ror] `<` → `<=` (not_detected, in MY_ASSERT)"
        )

    def test_the_warning_of_a_survivor_of_no_known_kind_names_the_assertion_alone(self) -> None:
        [entry] = combine([result(LESS, "t", MutantState.SURVIVED, assertion="MY_ASSERT")])
        self.assertTrue(compiler_warning(entry, Path("/project")).endswith("`<` → `<=` (in MY_ASSERT)"))

    def test_the_hint_is_to_test_that_the_assertion_fails_or_to_leave_it_unmutated(self) -> None:
        self.assertEqual(
            hint(self.in_assertion),
            "test that `MY_ASSERT` fails, or name it under `arid` in mutant_strain.toml",
        )

    def test_the_score_is_given_without_the_mutants_in_assertions_as_well(self) -> None:
        # Two of the three mutants outside an assertion are detected.
        self.assertEqual(
            assertion_note(self.combined),
            "66.7% without the 2 mutants in assertion macros, 1 of which survived",
        )

    def test_one_mutant_in_an_assertion_is_counted_in_the_singular(self) -> None:
        note = assertion_note(self.combined[:1] + self.combined[2:])
        self.assertEqual(note, "66.7% without the 1 mutant in assertion macros, 1 of which survived")

    def test_without_a_scored_mutant_in_an_assertion_there_is_one_score(self) -> None:
        self.assertIsNone(assertion_note(self.combined[2:]))
        not_built = combine([result(LESS, "t", MutantState.COMPILE_ERROR, assertion="MY_ASSERT")])
        self.assertIsNone(assertion_note(not_built))

    def test_the_markdown_summary_gives_the_second_score_under_the_first(self) -> None:
        lines = markdown_summary(self.combined, threshold=None).splitlines()
        self.assertEqual(
            lines[2:5],
            [
                "**Mutation score: 60.0%**",
                "",
                "66.7% without the 2 mutants in assertion macros, 1 of which survived",
            ],
        )
        self.assertIn(
            "- `src/math.cpp:4:9` `<` → `<=` (not_detected, in MY_ASSERT): test that `MY_ASSERT` fails, or name it "
            "under `arid` in mutant_strain.toml",
            lines,
        )

    def test_the_html_report_gives_the_second_score_after_the_counts(self) -> None:
        page = html_report(self.combined, {"src/math.cpp": "", "src/other.cpp": ""}).splitlines()
        counts = page.index("<p>5 mutants: killed 3, survived 2</p>")
        self.assertEqual(
            page[counts + 1], "<p>66.7% without the 2 mutants in assertion macros, 1 of which survived</p>"
        )

    def test_the_html_report_of_a_run_without_assertions_has_no_second_score(self) -> None:
        page = html_report(self.combined[2:], {"src/math.cpp": "", "src/other.cpp": ""})
        self.assertNotIn("without the", page)

    def test_the_markdown_summary_of_a_run_without_assertions_has_no_second_score(self) -> None:
        lines = markdown_summary(self.combined[2:], threshold=None).splitlines()
        self.assertEqual(lines[2:5], ["**Mutation score: 66.7%**", "", "3 mutants: killed 2, survived 1"])


class ConsoleOutputTest(unittest.TestCase):
    def test_summary_line(self) -> None:
        results = (
            [result(LESS, "parser_tests", MutantState.KILLED)] * 31
            + [result(LESS, "parser_tests", MutantState.KILLED_BY_SANITIZER)] * 4
            + [result(LESS, "parser_tests", MutantState.TIMEOUT)]
            + [result(LESS, "parser_tests", MutantState.SURVIVED)] * 5
        )
        self.assertEqual(
            summary_line("parser_tests", results, width=12),
            "parser_tests   score 87.8%   killed 31  sanitizer 4  timeout 1  survived 5",
        )

    def test_summary_without_scored_mutants(self) -> None:
        self.assertEqual(
            summary_line("t", [result(LESS, "t", MutantState.COMPILE_ERROR)], width=1),
            "t   score n/a   killed 0  sanitizer 0  timeout 0  survived 0",
        )

    def test_summary_of_a_test_that_was_not_given_every_mutant_has_no_score(self) -> None:
        self.assertEqual(
            summary_line("t2", [result(LESS, "t2", MutantState.SURVIVED)] * 21, width=2, spared=11),
            "t2   score n/a (11 skipped: killed by an earlier test)   killed 0  sanitizer 0  timeout 0  survived 21",
        )

    def test_compiler_style_warning(self) -> None:
        combined = combine([result(LESS, "t", MutantState.SURVIVED, SurvivorKind.NOT_REACHED)])[0]
        self.assertEqual(
            compiler_warning(combined, Path("/src")),
            "/src/src/math.cpp:4:9: warning: survived [ror] `<` → `<=` (not_reached)",
        )

    def test_action_items(self) -> None:
        combined = combine(
            [
                result(LESS, "t1", MutantState.SURVIVED, SurvivorKind.NOT_REACHED, function="clamp(int)"),
                result(PLUS, "t1", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED, function="offset(int)"),
                result(PLUS, "t2", MutantState.KILLED, function="offset(int)"),
                result(AND, "t2", MutantState.SURVIVED, function=None),
            ]
        )
        self.assertEqual(
            action_items(combined, limit=None),
            [
                "test t1 kills nothing: its assertions never fail on a mutant",
                "src/math.cpp:4 `<` → `<=` survived (not_reached), the only mutant tested in clamp(): "
                "add a test input that takes the other branch",
                "src/math.cpp:13 `&&` → `||` survived: add a test where `&&` and `||` give different results",
            ],
        )

    def test_the_survivors_in_the_calls_of_an_assertion_macro_are_one_action_item(self) -> None:
        not_detected = (MutantState.SURVIVED, SurvivorKind.NOT_DETECTED)
        combined = combine(
            [
                result(LESS, "t", *not_detected, function="at(int)", assertion="MY_ASSERT"),
                result(AND, "t", *not_detected, function="at(int)", assertion="MY_ASSERT"),
                result(PLUS, "t", *not_detected, function="at(int)"),
                result(OTHER, "t", MutantState.KILLED, function="other()"),
            ]
        )
        self.assertEqual(
            action_items(combined, limit=None),
            [
                "2 survivors in calls of `MY_ASSERT`: a changed assertion that still holds; test that the assertion "
                "fails, or name `MY_ASSERT` under `arid` in mutant_strain.toml to leave its calls unmutated",
                "src/math.cpp:9 `+` → `-` survived (not_detected), the only mutant tested in at(): "
                "assert the computed value",
            ],
        )

    def test_the_mutants_in_an_assertion_say_nothing_of_whether_a_function_is_tested(self) -> None:
        survived = [
            result(mutant, "t", MutantState.SURVIVED, function="at(int)", assertion="assert") for mutant in (LESS, AND)
        ]
        combined = combine([*survived, result(OTHER, "t", MutantState.KILLED, function="other()")])
        [item] = action_items(combined, limit=None)
        self.assertTrue(item.startswith("2 survivors in calls of `assert`: "), item)

    def survivors_in(self, function: str, *mutants: Mutant) -> list[MutantResult]:
        return [result(mutant, "t", MutantState.SURVIVED, function=function) for mutant in mutants]

    def test_a_function_is_pseudo_tested_when_two_mutants_survive_in_it_and_none_is_detected(self) -> None:
        combined = combine(
            [*self.survivors_in("clamp(int)", LESS, PLUS), result(AND, "t", MutantState.KILLED, function="both(bool)")]
        )
        self.assertEqual(
            action_items(combined, limit=None),
            [
                "clamp() is pseudo-tested: 2 mutants survive in it and none is detected, so nothing checks its result",
                "src/math.cpp:4 `<` → `<=` survived: add a test where `<` and `<=` give different results",
                "src/math.cpp:9 `+` → `-` survived: assert the computed value",
            ],
        )

    def test_the_line_of_a_pseudo_tested_function_counts_its_survivors(self) -> None:
        [first, *_] = action_items(combine(self.survivors_in("clamp(int)", LESS, PLUS, AND)), limit=None)
        self.assertEqual(
            first,
            "clamp() is pseudo-tested: 3 mutants survive in it and none is detected, so nothing checks its result",
        )

    def test_one_surviving_mutant_does_not_make_a_function_pseudo_tested(self) -> None:
        # One `&&` that can be `||` shows a case no test has, not that nothing checks what the function returns.
        items = action_items(combine(self.survivors_in("both(bool, bool)", AND)), limit=None)
        self.assertEqual(
            items,
            [
                "test t kills nothing: its assertions never fail on a mutant",
                "src/math.cpp:13 `&&` → `||` survived, the only mutant tested in both(): "
                "add a test where `&&` and `||` give different results",
            ],
        )

    def test_a_function_with_a_detected_mutant_is_not_pseudo_tested_whatever_survives_in_it(self) -> None:
        combined = combine(
            [*self.survivors_in("clamp(int)", LESS, PLUS), result(AND, "t", MutantState.TIMEOUT, function="clamp(int)")]
        )
        self.assertEqual(
            action_items(combined, limit=None),
            [
                "src/math.cpp:4 `<` → `<=` survived: add a test where `<` and `<=` give different results",
                "src/math.cpp:9 `+` → `-` survived: assert the computed value",
            ],
        )

    def test_a_survivor_beside_a_detected_mutant_of_its_function_is_not_the_only_one_tested(self) -> None:
        combined = combine(
            [*self.survivors_in("clamp(int)", LESS), result(PLUS, "t", MutantState.KILLED, function="clamp(int)")]
        )
        self.assertEqual(
            action_items(combined, limit=None),
            ["src/math.cpp:4 `<` → `<=` survived: add a test where `<` and `<=` give different results"],
        )

    def test_a_mutant_that_did_not_build_is_not_one_that_was_tested(self) -> None:
        combined = combine(
            [
                *self.survivors_in("clamp(int)", LESS),
                result(PLUS, "t", MutantState.COMPILE_ERROR, function="clamp(int)"),
                result(AND, "t", MutantState.KILLED, function="both(bool)"),
            ]
        )
        self.assertEqual(
            action_items(combined, limit=None),
            [
                "src/math.cpp:4 `<` → `<=` survived, the only mutant tested in clamp(): "
                "add a test where `<` and `<=` give different results"
            ],
        )

    def test_a_killed_mutant_that_is_the_only_one_of_its_function_gets_no_line(self) -> None:
        self.assertEqual(
            action_items(combine([result(AND, "t", MutantState.KILLED, function="both(bool)")]), limit=None), []
        )

    def test_a_test_that_was_not_given_every_mutant_is_not_said_to_kill_nothing(self) -> None:
        combined = combine(
            [
                result(PLUS, "t1", MutantState.KILLED, function=None),
                result(AND, "t1", MutantState.SURVIVED, function=None),
                result(AND, "t2", MutantState.SURVIVED, function=None),
                result(AND, "t3", MutantState.SURVIVED, function=None),
            ]
        )
        self.assertEqual(
            action_items(combined, limit=None, spared=["t2"]),
            [
                "test t3 kills nothing: its assertions never fail on a mutant",
                "src/math.cpp:13 `&&` → `||` survived: add a test where `&&` and `||` give different results",
            ],
        )

    def test_action_items_are_limited(self) -> None:
        combined = combine([result(LESS, "t1", MutantState.SURVIVED, function=None)])
        self.assertEqual(len(action_items(combined, limit=1)), 1)


SOURCE = (
    "#include <cmath>\n"
    "\n"
    "int abs(int value)\n"
    "{\tif (value < 0) { return -value; }\n"
    "  return value;\n"
    "}\n"
    "\n"
    "\n"
    "int add(int lhs, int rhs) { return lhs + rhs; }\n"
)
OTHER = Mutant(file="src/other.cpp", line=1, column=1, offset=0, operator="ror", original="==", replacement="!=")


class HintTest(unittest.TestCase):
    def survivor(self, operator: str, original: str, replacement: str) -> CombinedResult:
        mutant = Mutant("src/bits.cpp", 3, 5, 40, operator, original, replacement)
        [entry] = combine([result(mutant, "t", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED)])
        return entry

    def test_an_assignment_that_survives_asks_for_the_updated_value_whatever_it_computes(self) -> None:
        for operator, original, replacement in (("asr", "+=", "-="), ("bsr", "<<=", ">>="), ("bsr", "|=", "&=")):
            with self.subTest(original=original):
                self.assertEqual(hint(self.survivor(operator, original, replacement)), "assert the updated value")

    def test_an_increment_that_survives_asks_for_the_updated_value(self) -> None:
        for original, replacement in (("++", "--"), ("--", "++")):
            with self.subTest(original=original):
                self.assertEqual(hint(self.survivor("uor", original, replacement)), "assert the updated value")

    def test_a_minus_sign_that_survives_asks_for_the_computed_value(self) -> None:
        self.assertEqual(hint(self.survivor("uod", "-", "+")), "assert the computed value")

    def test_a_not_that_survives_asks_for_what_the_negated_value_decides(self) -> None:
        self.assertEqual(hint(self.survivor("uod", "!", "!!")), "assert what the negated value decides")

    def test_a_returned_value_that_survives_asks_for_what_the_function_returns(self) -> None:
        self.assertEqual(hint(self.survivor("rvr", "a + b", "!(a + b)")), "assert what the function returns")

    def test_a_skipped_statement_that_survives_asks_for_what_it_does(self) -> None:
        self.assertEqual(
            hint(self.survivor("sdl", "total = sum;", "if (false) { total = sum; }")),
            "assert what the statement does: a test passes without it",
        )

    def test_a_body_left_at_once_that_survives_asks_for_what_the_function_does(self) -> None:
        self.assertEqual(
            hint(self.survivor("sdl", "{", "{ return;")),
            "assert what the function does: a test passes when it does nothing",
        )

    def test_a_bitwise_operator_or_a_shift_that_survives_asks_for_a_test_that_tells_the_two_apart(self) -> None:
        self.assertEqual(hint(self.survivor("bor", "&", "|")), "add a test where `&` and `|` give different results")
        self.assertEqual(
            hint(self.survivor("sor", "<<", ">>")), "add a test where `<<` and `>>` give different results"
        )


class SourceExcerptTest(unittest.TestCase):
    def test_caret_points_at_the_operator_and_the_fix_it_shows_the_replacement(self) -> None:
        mutant = Mutant(
            file="src/math.cpp", line=4, column=13, offset=0, operator="ror", original="<", replacement="<="
        )
        self.assertEqual(
            source_excerpt(mutant, SOURCE),
            [
                "    4 | {   if (value < 0) { return -value; }",
                "      |               ^",
                "      |               <=",
            ],
        )

    def test_multi_character_operators_are_underlined(self) -> None:
        mutant = Mutant(
            file="src/math.cpp", line=1, column=1, offset=0, operator="lcr", original="&&", replacement="||"
        )
        self.assertEqual(source_excerpt(mutant, "&& x\n"), ["    1 | && x", "      | ^~", "      | ||"])

    def test_lines_past_the_end_of_the_source_give_no_excerpt(self) -> None:
        self.assertEqual(source_excerpt(AND, "one line\n"), [])


class FileScoresTest(unittest.TestCase):
    def test_scores_are_grouped_by_file(self) -> None:
        combined = combine(
            [
                result(LESS, "t", MutantState.KILLED),
                result(PLUS, "t", MutantState.SURVIVED),
                result(AND, "t", MutantState.COMPILE_ERROR),
                result(OTHER, "t", MutantState.TIMEOUT),
            ]
        )
        self.assertEqual(
            file_scores(combined),
            [
                FileScore(file="src/math.cpp", mutants=3, detected=1, survived=1),
                FileScore(file="src/other.cpp", mutants=1, detected=1, survived=0),
            ],
        )
        self.assertEqual(file_scores(combined)[0].score, 0.5)
        self.assertIsNone(FileScore(file="f", mutants=1, detected=0, survived=0).score)


class MarkdownSummaryTest(unittest.TestCase):
    def test_each_note_about_what_could_not_be_mutated_is_a_paragraph_of_its_own(self) -> None:
        notes = ["2 lines are only evaluated by the compiler", "src/table.hpp is executed by no test"]
        self.assertEqual(
            markdown_summary([], threshold=None, no_mutants="No source line changed.", notes=notes).splitlines()[2:],
            [
                "**Nothing was mutation tested.** No source line changed.",
                "",
                "⚠️ 2 lines are only evaluated by the compiler",
                "",
                "⚠️ src/table.hpp is executed by no test",
            ],
        )

    def test_summary_has_score_files_and_survivors(self) -> None:
        combined = combine(
            [
                result(LESS, "t", MutantState.KILLED),
                result(PLUS, "t", MutantState.SURVIVED, SurvivorKind.NOT_DETECTED),
                result(OTHER, "t", MutantState.SURVIVED, function=None),
            ]
        )
        self.assertEqual(
            markdown_summary(combined, threshold=50.0).splitlines(),
            [
                "## mutant_strain mutation testing",
                "",
                "**Mutation score: 33.3%** ❌ below the 50% threshold",
                "",
                "3 mutants: killed 1, survived 2",
                "",
                "| File | Mutants | Detected | Survived | Score |",
                "| --- | ---: | ---: | ---: | ---: |",
                "| `src/math.cpp` | 2 | 1 | 1 | 50.0% |",
                "| `src/other.cpp` | 1 | 0 | 1 | 0.0% |",
                "",
                "### Survivors (2)",
                "",
                "- `src/math.cpp:9:12` `+` → `-` (not_detected): assert the computed value",
                "- `src/other.cpp:1:1` `==` → `!=`: add a test where `==` and `!=` give different results",
            ],
        )

    def test_summary_without_survivors_meets_the_threshold(self) -> None:
        markdown = markdown_summary(combine([result(LESS, "t", MutantState.KILLED)]), threshold=90.0)
        self.assertIn("**Mutation score: 100.0%** ✅ meets the 90% threshold\n", markdown)
        self.assertNotIn("Survivors", markdown)

    def test_summary_without_mutants_says_nothing_was_tested_and_why(self) -> None:
        self.assertEqual(
            markdown_summary([], threshold=None, no_mutants="No source line changed since main."),
            "## mutant_strain mutation testing\n\n**Nothing was mutation tested.** No source line changed since main.\n",
        )
        self.assertIn("No mutants were generated.", markdown_summary([], threshold=None))

    def test_pipes_in_file_names_do_not_break_the_table(self) -> None:
        pipe = Mutant(file="a|b.cpp", line=1, column=1, offset=0, operator="lcr", original="||", replacement="&&")
        markdown = markdown_summary(combine([result(pipe, "t", MutantState.SURVIVED)]), threshold=None)
        self.assertIn("| `a\\|b.cpp` |", markdown)


class HtmlReportTest(unittest.TestCase):
    def test_report_shows_escaped_source_with_its_mutants(self) -> None:
        combined = combine(
            [
                result(LESS, "t1", MutantState.KILLED),
                result(PLUS, "t1", MutantState.SURVIVED, SurvivorKind.NOT_REACHED),
            ]
        )
        page = html_report(combined, {"src/math.cpp": SOURCE})
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        self.assertIn("<title>mutant_strain mutation report: 50.0%</title>", page)
        self.assertIn("#include &lt;cmath&gt;", page)
        self.assertIn('id="src/math.cpp:4"', page)
        self.assertIn('class="line survived"', page)
        self.assertIn('class="line killed"', page)
        self.assertIn("<code>&lt;</code> → <code>&lt;=</code>", page)
        self.assertIn("killed by t1", page)
        self.assertIn(NOT_REACHED_HINT, page)
        self.assertIn('href="#src/math.cpp:9"', page)
        self.assertNotIn("<script", page)

    def test_the_page_is_one_html_document_that_starts_with_the_score(self) -> None:
        combined = combine([result(LESS, "t1", MutantState.KILLED), result(PLUS, "t1", MutantState.SURVIVED)])
        page = html_report(combined, {"src/math.cpp": SOURCE})
        lines = page.splitlines()
        self.assertEqual(
            lines[:3],
            [
                "<!DOCTYPE html>",
                '<html lang="en"><head><meta charset="utf-8">',
                "<title>mutant_strain mutation report: 50.0%</title>",
            ],
        )
        heading = lines.index("<h1>mutant_strain mutation report</h1>")
        self.assertEqual(
            lines[heading + 1 : heading + 3],
            ['<div class="score low">50.0%</div>', "<p>2 mutants: killed 1, survived 1</p>"],
        )
        self.assertTrue(page.endswith("\n</body></html>\n"), page[-40:])

    def test_report_without_mutants(self) -> None:
        page = html_report([], {}, "No source line changed since a<b.")
        self.assertIn("<title>mutant_strain mutation report: n/a</title>", page)
        self.assertIn("<strong>Nothing was mutation tested.</strong> No source line changed since a&lt;b.", page)


class MutationTestingElementsTest(unittest.TestCase):
    def test_schema_shape(self) -> None:
        combined = combine(
            [
                result(LESS, "t1", MutantState.KILLED_BY_SANITIZER),
                result(PLUS, "t1", MutantState.COMPILE_ERROR),
            ]
        )
        report = mutation_testing_elements(combined, {"src/math.cpp": "source text"})
        self.assertEqual(report["schemaVersion"], "1")
        self.assertEqual(report["thresholds"], {"high": 80, "low": 60})
        file_report = report["files"]["src/math.cpp"]
        self.assertEqual(file_report["language"], "cpp")
        self.assertEqual(file_report["source"], "source text")
        self.assertEqual(
            file_report["mutants"][0],
            {
                "id": LESS.id,
                "mutatorName": "ror",
                "replacement": "<=",
                "location": {"start": {"line": 4, "column": 9}, "end": {"line": 4, "column": 10}},
                "status": "Killed",
                "statusReason": "killed_by_sanitizer",
                "killedBy": ["t1"],
                "coveredBy": ["t1"],
            },
        )
        self.assertEqual(file_report["mutants"][1]["status"], "CompileError")

    def test_a_mutant_in_the_call_of_an_assertion_macro_says_so_in_its_description(self) -> None:
        combined = combine(
            [result(LESS, "t1", MutantState.SURVIVED, assertion="MY_ASSERT"), result(PLUS, "t1", MutantState.KILLED)]
        )
        in_assertion, outside = mutation_testing_elements(combined, {"src/math.cpp": ""})["files"]["src/math.cpp"][
            "mutants"
        ]
        self.assertEqual(in_assertion["description"], "in a call of MY_ASSERT")
        self.assertNotIn("description", outside)


class EventLogTest(unittest.TestCase):
    def test_events_are_written_as_json_lines_and_echoed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            echo = io.StringIO()
            with EventLog(path, echo=echo) as events:
                events.emit("baseline", test="t1", status="ok")
                events.emit("mutant", test="t1", id="abcd1234", state=MutantState.KILLED)
            lines = path.read_text().splitlines()
            self.assertEqual([json.loads(line)["event"] for line in lines], ["baseline", "mutant"])
            self.assertEqual(json.loads(lines[1])["state"], "killed")
            self.assertEqual(echo.getvalue().splitlines(), lines)

    def test_previous_results_are_read_back_for_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            with EventLog(path) as events:
                events.emit("mutant", test="t1", id="abcd1234", state=MutantState.SURVIVED, survivor="not_reached")
            with EventLog(path, resume=True) as events:
                self.assertEqual(
                    events.previous_results(),
                    {("t1", "abcd1234"): (MutantState.SURVIVED, SurvivorKind.NOT_REACHED)},
                )
                events.emit("mutant", test="t2", id="abcd1234", state=MutantState.KILLED)
            self.assertEqual(len(path.read_text().splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
