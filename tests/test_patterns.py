import unittest

from mutant_strain.mutators import Mutant
from mutant_strain.patterns import (
    AND_TO_OR,
    BOUNDARY,
    find_assertions,
    find_hotspots,
    find_patterns,
    pattern_lines,
    patterns_json,
)
from mutant_strain.results import CombinedResult, MutantState, SurvivorKind


def entry(
    original: str,
    replacement: str,
    operator: str = "ror",
    file: str = "src/parser.cpp",
    state: MutantState = MutantState.SURVIVED,
    function: str | None = "accept(char)",
    survivor: SurvivorKind | None = SurvivorKind.NOT_DETECTED,
    offset: int = 0,
    assertion: str | None = None,
) -> CombinedResult:
    mutant = Mutant(file, 1, offset + 1, offset, operator, original, replacement)
    return CombinedResult(mutant, state, survivor, function, (), ("t",), assertion)


class PatternsTest(unittest.TestCase):
    def test_survivors_group_by_the_kind_of_change_and_file(self) -> None:
        combined = [
            entry("&&", "||", "lcr", offset=1),
            entry("&&", "||", "lcr", offset=2),
            entry("&&", "||", "lcr", offset=3),
            entry("<", "<=", offset=4),
            entry(">=", ">", offset=5),
            entry("&&", "||", "lcr", file="src/lexer.cpp", offset=6),
            entry("&&", "||", "lcr", state=MutantState.KILLED, offset=7),
        ]
        patterns = find_patterns(combined)
        self.assertEqual(
            [(pattern.family, pattern.file, len(pattern.mutant_ids)) for pattern in patterns],
            [(AND_TO_OR, "src/parser.cpp", 3), (BOUNDARY, "src/parser.cpp", 2)],
        )
        self.assertEqual(
            patterns[0].summary(),
            "3 survivors turn `&&` into `||` in parser.cpp: add inputs that must be rejected, "
            "since the tests check only what is accepted",
        )

    def test_survivors_that_change_a_bitwise_or_shift_operator_are_one_pattern_of_their_file(self) -> None:
        combined = [
            entry("&", "|", "bor", offset=1),
            entry("<<", ">>", "sor", offset=2),
            entry("|=", "&=", "bsr", offset=3),
            entry("+", "-", "aor", offset=4),
        ]
        [pattern] = find_patterns(combined)
        self.assertEqual(
            pattern.summary(),
            "3 survivors change a bitwise or shift operator in parser.cpp: assert the resulting bits, with operands "
            "for which the two operators give different ones",
        )
        self.assertEqual(pattern.family.kind, "bitwise")

    def test_each_survivor_is_in_one_primary_pattern_at_most(self) -> None:
        combined = [
            entry(original, replacement, offset=index)
            for index, (original, replacement) in enumerate(
                [("<", "<="), ("<", ">="), ("<=", "<"), ("<=", ">"), ("==", "!="), ("!=", "==")]
            )
        ]
        ids = [mutant_id for pattern in find_patterns(combined) for mutant_id in pattern.mutant_ids]
        self.assertEqual(sorted(ids), sorted(item.mutant.id for item in combined))
        self.assertEqual(len(ids), len(set(ids)))

    def test_hotspots_split_new_inputs_from_stronger_assertions(self) -> None:
        combined = [
            entry("+", "-", "aor", function="scale(int)", survivor=SurvivorKind.NOT_REACHED, offset=1),
            entry("*", "/", "aor", function="scale(int)", survivor=SurvivorKind.NOT_REACHED, offset=2),
            entry("<", "<=", function="scale(int)", offset=3),
            entry("<", "<=", function="clamp(int)", offset=4),
        ]
        [hotspot] = find_hotspots(combined)
        self.assertEqual(hotspot.summary(), "scale() in parser.cpp has 3 survivors: 2 not_reached, 1 not_detected")

    def test_survivors_that_turn_or_into_and_are_a_pattern_of_their_own(self) -> None:
        combined = [entry("||", "&&", "lcr", offset=1), entry("||", "&&", "lcr", offset=2), entry("&&", "||", "lcr")]
        [pattern] = find_patterns(combined)
        self.assertEqual(
            pattern.summary(),
            "2 survivors turn `||` into `&&` in parser.cpp: add an input that satisfies only one of the alternatives",
        )

    def test_survivors_that_change_an_arithmetic_operator_or_assignment_are_one_pattern(self) -> None:
        combined = [entry("+", "-", "aor", offset=1), entry("*=", "/=", "asr", offset=2)]
        [pattern] = find_patterns(combined)
        self.assertEqual(
            pattern.summary(),
            "2 survivors change an arithmetic operator in parser.cpp: assert the computed values, not just that "
            "there are results",
        )

    def test_a_survivor_that_changes_an_increment_is_of_the_arithmetic_pattern(self) -> None:
        combined = [entry("+", "-", "aor", offset=1), entry("++", "--", "uor", offset=2)]
        [pattern] = find_patterns(combined)
        self.assertEqual((pattern.family.kind, len(pattern.mutant_ids)), ("arithmetic", 2))

    def test_a_survivor_that_cancels_a_minus_sign_is_of_the_arithmetic_pattern(self) -> None:
        combined = [entry("+", "-", "aor", offset=1), entry("-", "+", "uod", offset=2)]
        [pattern] = find_patterns(combined)
        self.assertEqual((pattern.family.kind, len(pattern.mutant_ids)), ("arithmetic", 2))

    def test_survivors_that_cancel_a_not_are_a_pattern_of_their_own(self) -> None:
        combined = [entry("!", "!!", "uod", offset=1), entry("!", "!!", "uod", offset=2), entry("-", "+", "uod")]
        [pattern] = find_patterns(combined)
        self.assertEqual(
            pattern.summary(),
            "2 survivors cancel a `!` in parser.cpp: assert what the negated values decide, not just that the code runs",
        )

    def test_survivors_that_replace_a_returned_value_are_a_pattern_of_their_own(self) -> None:
        combined = [entry("ok", "!(ok)", "rvr", offset=1), entry("p", "nullptr", "rvr", offset=2)]
        [pattern] = find_patterns(combined)
        self.assertEqual(
            pattern.summary(),
            "2 survivors replace a returned value in parser.cpp: assert what the functions return, not just that "
            "they run",
        )

    def test_survivors_that_skip_a_statement_or_a_body_are_a_pattern_of_their_own(self) -> None:
        combined = [entry("g(p);", "if (false) { g(p); }", "sdl", offset=1), entry("{", "{ return;", "sdl", offset=2)]
        [pattern] = find_patterns(combined)
        self.assertEqual(
            pattern.summary(),
            "2 survivors skip a statement in parser.cpp: assert what the statements change, not just that the code "
            "runs",
        )

    def two_survivors_of_one_function(self) -> list[CombinedResult]:
        return [
            entry("&&", "||", "lcr", offset=1),
            entry("&&", "||", "lcr", survivor=SurvivorKind.NOT_REACHED, offset=2),
        ]

    def test_report_json_has_what_a_pattern_says_and_the_mutants_it_is_about(self) -> None:
        combined = self.two_survivors_of_one_function()
        pattern, _ = patterns_json(combined)
        self.assertEqual(
            pattern,
            {
                "kind": "and-to-or",
                "primary": True,
                "file": "src/parser.cpp",
                "survivors": 2,
                "summary": "2 survivors turn `&&` into `||` in parser.cpp: add inputs that must be rejected, "
                "since the tests check only what is accepted",
                "advice": "add inputs that must be rejected, since the tests check only what is accepted",
                "mutants": [item.mutant.id for item in combined],
            },
        )

    def test_report_json_marks_hotspots_as_not_primary(self) -> None:
        combined = self.two_survivors_of_one_function()
        _, hotspot = patterns_json(combined)
        self.assertEqual(
            hotspot,
            {
                "kind": "hotspot",
                "primary": False,
                "file": "src/parser.cpp",
                "function": "accept(char)",
                "survivors": 2,
                "notReached": 1,
                "notDetected": 1,
                "summary": "accept() in parser.cpp has 2 survivors: 1 not_reached, 1 not_detected",
                "mutants": [item.mutant.id for item in combined],
            },
        )

    def test_survivors_of_a_class_that_no_kind_of_change_describes_are_no_pattern(self) -> None:
        # Every class of today has its kind; one that is added later is not taken for another one.
        combined = [entry("++", "--", "uoi", offset=1), entry("++", "--", "uoi", offset=2)]
        self.assertEqual(find_patterns(combined), [])

    def test_a_single_survivor_is_not_a_pattern(self) -> None:
        self.assertEqual(pattern_lines([entry("&&", "||", "lcr", function=None)]), [])


IN_MY_ASSERT = (
    "a changed assertion that still holds; test that the assertion fails, or name `MY_ASSERT` under `arid` in "
    "mutant_strain.toml to leave its calls unmutated"
)


class AssertionsTest(unittest.TestCase):
    """The survivors in the calls of an assertion macro are a group of their own, whatever change each makes."""

    def setUp(self) -> None:
        self.combined = [
            entry("<", "<=", assertion="assert", offset=1),
            entry("<", "<=", assertion="MY_ASSERT", offset=2),
            entry("&&", "||", "lcr", assertion="MY_ASSERT", file="src/lexer.cpp", offset=3),
            entry("<", ">=", assertion="MY_ASSERT", state=MutantState.KILLED, offset=4),
            entry(">", ">=", offset=5),
        ]

    def test_the_survivors_in_the_calls_of_a_macro_are_one_group_whatever_their_file(self) -> None:
        groups = find_assertions(self.combined)
        self.assertEqual([(group.macro, len(group.mutant_ids)) for group in groups], [("MY_ASSERT", 2), ("assert", 1)])
        self.assertEqual(groups[0].mutant_ids, tuple(entry.mutant.id for entry in self.combined[1:3]))

    def test_groups_of_the_same_size_are_in_the_order_of_their_names(self) -> None:
        combined = [entry("<", "<=", assertion=macro, offset=offset) for offset, macro in enumerate("cab")]
        self.assertEqual([group.macro for group in find_assertions(combined)], ["a", "b", "c"])

    def test_the_line_of_a_group_names_the_macro_and_the_setting_that_leaves_its_calls_unmutated(self) -> None:
        many, one = find_assertions(self.combined)
        self.assertEqual(many.summary(), f"2 survivors in calls of `MY_ASSERT`: {IN_MY_ASSERT}")
        self.assertTrue(one.summary().startswith("1 survivor in calls of `assert`: a changed assertion"))

    def test_a_survivor_in_an_assertion_is_in_no_pattern_of_its_kind_of_change(self) -> None:
        # Three comparisons whose limit moved survive in one file, and only one of them is outside an assertion.
        self.assertEqual(find_patterns([*self.combined, entry("<", "<=", assertion="MY_ASSERT", offset=6)]), [])

    def test_the_lines_start_with_the_macros_that_two_survivors_or_more_lie_in(self) -> None:
        both_outside = [entry(">", ">=", offset=6), entry(">", ">=", function=None, offset=7)]
        self.assertEqual(
            pattern_lines([*self.combined, *both_outside]),
            [
                f"2 survivors in calls of `MY_ASSERT`: {IN_MY_ASSERT}",
                "3 survivors move a comparison's limit by one in parser.cpp: add a test exactly at the limit",
                "hotspot: accept() in parser.cpp has 4 survivors: 4 not_detected",
            ],
        )

    def test_report_json_has_the_macros_that_two_survivors_or_more_lie_in(self) -> None:
        [group, hotspot] = patterns_json(self.combined)
        self.assertEqual(
            group,
            {
                "kind": "assertion",
                "primary": True,
                "macro": "MY_ASSERT",
                "survivors": 2,
                "summary": f"2 survivors in calls of `MY_ASSERT`: {IN_MY_ASSERT}",
                "advice": IN_MY_ASSERT,
                "mutants": [entry.mutant.id for entry in self.combined[1:3]],
            },
        )
        self.assertEqual(hotspot["kind"], "hotspot")


if __name__ == "__main__":
    unittest.main()
