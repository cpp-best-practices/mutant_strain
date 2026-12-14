import unittest

from mutant_strain.mutators import Mutant, Suppressions, apply_mutant, generate_mutants, suppressions


def summary(source: str) -> list[tuple[str, str, str]]:
    return [(mutant.operator, mutant.original, mutant.replacement) for mutant in generate_mutants("f.cpp", source)]


class GenerateMutantsTest(unittest.TestCase):
    def test_relational_operator_replacement(self) -> None:
        self.assertEqual(summary("bool f(int a, int b) { return a < b; }"), [("ror", "<", "<="), ("ror", "<", ">=")])

    def test_equality_operator_replacement(self) -> None:
        self.assertEqual(summary("x == y; x != y;"), [("ror", "==", "!="), ("ror", "!=", "==")])

    def test_logical_connector_replacement(self) -> None:
        self.assertEqual(summary("bool d = a && b || c;"), [("lcr", "&&", "||"), ("lcr", "||", "&&")])

    def test_arithmetic_operator_replacement(self) -> None:
        self.assertEqual(
            summary("r = a + b - c * d / e % f;"),
            [("aor", "+", "-"), ("aor", "-", "+"), ("aor", "*", "/"), ("aor", "/", "*"), ("aor", "%", "*")],
        )

    def test_assignment_operator_replacement(self) -> None:
        self.assertEqual(summary("a += 1; b *= 2;"), [("asr", "+=", "-="), ("asr", "*=", "/=")])

    def test_unary_operators_are_not_mutated(self) -> None:
        self.assertEqual(summary("return -x; y = *p; z = (-1);"), [])

    def test_template_brackets_are_not_mutated(self) -> None:
        source = "std::vector<std::pair<int, long>> v; auto n = static_cast<int>(x); template <typename T> void g();"
        self.assertEqual(summary(source), [])

    def test_comparison_that_looks_like_a_template_start_is_mutated(self) -> None:
        self.assertEqual(summary("for (i = 0; i < n; ++i) {}"), [("ror", "<", "<="), ("ror", "<", ">=")])

    def test_comparison_with_call_is_mutated(self) -> None:
        self.assertEqual(len(summary("if (i < v.size()) {}")), 2)

    def test_operator_overload_names_are_not_mutated(self) -> None:
        self.assertEqual(summary("bool operator<(const T &) const; bool operator==(const T &) const;"), [])

    def test_line_filter(self) -> None:
        mutants = generate_mutants("f.cpp", "a + b;\nc - d;\n", lines={2})
        self.assertEqual([(mutant.line, mutant.original) for mutant in mutants], [(2, "-")])

    def test_locations(self) -> None:
        mutant = generate_mutants("f.cpp", "int x;\n  y == z;")[0]
        self.assertEqual((mutant.line, mutant.column, mutant.end_column, mutant.offset), (2, 5, 7, 11))

    def test_max_per_line(self) -> None:
        mutants = generate_mutants("f.cpp", "a < b && c < d;\ne + f;", max_per_line=2)
        self.assertEqual([(mutant.line, mutant.replacement) for mutant in mutants], [(1, "<="), (1, ">="), (2, "-")])


class MutantIdTest(unittest.TestCase):
    def test_id_is_eight_hex_digits_and_stable(self) -> None:
        mutant = Mutant(file="src/a.cpp", line=3, column=7, offset=40, operator="ror", original="<", replacement="<=")
        same = Mutant(file="src/a.cpp", line=3, column=7, offset=40, operator="ror", original="<", replacement="<=")
        self.assertRegex(mutant.id, r"^[0-9a-f]{8}$")
        self.assertEqual(mutant.id, same.id)

    def test_id_depends_on_replacement(self) -> None:
        first, second = generate_mutants("f.cpp", "a < b;")
        self.assertNotEqual(first.id, second.id)


class ApplyMutantTest(unittest.TestCase):
    def test_replaces_only_the_operator(self) -> None:
        source = "int f() { return a < b; }"
        mutant = generate_mutants("f.cpp", source)[0]
        self.assertEqual(apply_mutant(source, mutant), "int f() { return a <= b; }")


ARID = ("MY_ASSERT", "LOG_*", "spdlog::*", "std::cerr")
# From the report of whole lines being suppressed: an assertion over two lines, and logging beside other code.
CALLS = """void f(int a, int b) {
    MY_ASSERT(a > 0 &&
              b < 10);
    LOG_INFO("sum", a + b); int c = a - b;
    if (a == b) { LOG_INFO("equal"); }
    (void)c;
}
"""


def suppressed(source: str, arid: tuple[str, ...] = ARID) -> list[tuple[int, str, str]]:
    """Each operator of `source` that is suppressed, with why, as (line, operator, reason)."""
    where = suppressions(source, arid)
    reasons = {(mutant.line, mutant.original): where.reason(mutant) for mutant in generate_mutants("f.cpp", source)}
    return [(line, operator, reason) for (line, operator), reason in reasons.items() if reason is not None]


class SuppressionsTest(unittest.TestCase):
    def test_an_arid_call_suppresses_from_its_first_offset_up_to_the_one_after_its_last(self) -> None:
        call = Suppressions(calls=((40, 50),))
        suppressed = {
            offset: call.reason(Mutant("src/a.cpp", 3, 7, offset, "aor", "+", "-")) is not None
            for offset in (39, 40, 49, 50)
        }
        self.assertEqual(suppressed, {39: False, 40: True, 49: True, 50: False})

    def test_a_mutate_off_comment_suppresses_its_line(self) -> None:
        self.assertEqual(
            suppressed("a + b; // mutate-off\nc + d;\n"), [(1, "+", "line suppressed by a mutate-off comment")]
        )

    def test_only_a_comment_that_says_mutate_off_suppresses_its_line(self) -> None:
        for source in ("a + b; // an ordinary comment\n", 'say("mutate-off") + b;\n'):
            with self.subTest(source=source):
                self.assertEqual(suppressed(source), [])

    def test_an_arid_call_suppresses_what_is_between_its_parentheses_and_nothing_else_on_its_lines(self) -> None:
        call = "inside a call that an arid pattern matches"
        self.assertEqual(suppressed(CALLS), [(2, ">", call), (2, "&&", call), (3, "<", call), (4, "+", call)])

    def test_the_calls_inside_an_arid_call_are_part_of_it(self) -> None:
        source = 'spdlog::info("{} {}", f(a + b), (c - d)); keep(e * g);\n'
        self.assertEqual([(line, operator) for line, operator, _ in suppressed(source)], [(1, "+"), (1, "-")])

    def test_what_is_streamed_into_an_arid_call_or_name_is_part_of_it_up_to_the_end_of_the_statement(self) -> None:
        for source in (
            'LOG_STREAM(INFO) << "sum " << a + b; int c = a - b;\n',
            "std::cerr << a + b\n          << '!'; int c = a - b;\n",
            "if (a > b) { LOG_STREAM(INFO) << a + b; } int c = a - b;\n",
            # The statement ends where the bracket around it closes, or with the source.
            "use(std::cerr << a + b) - c;\n",
            "std::cerr << a + b",
        ):
            with self.subTest(source=source):
                self.assertEqual([operator for _, operator, _ in suppressed(source)], ["+"])

    def test_the_brackets_inside_what_is_streamed_do_not_end_the_statement(self) -> None:
        source = "std::cerr << f((a + b)) << c - d; int e = g * h;\n"
        self.assertEqual([operator for _, operator, _ in suppressed(source)], ["+", "-"])

    def test_an_arid_call_ends_with_its_closing_parenthesis(self) -> None:
        cases = {
            # A macro that is given an operator: the last token before the parenthesis is part of the call.
            "LOG_CMP(a, b, <); int c = a - b;\n": ["<"],
            # What follows the parenthesis directly is not.
            "int c = LOG_INFO(a + b)-d;\n": ["+"],
        }
        for source, operators in cases.items():
            with self.subTest(source=source):
                self.assertEqual([operator for _, operator, _ in suppressed(source)], operators)

    def test_an_arid_call_is_found_right_after_another_name_and_before_a_name_the_source_ends_in(self) -> None:
        for source in ("return LOG_INFO(a + b);\n", "LOG_INFO(a + b); std::"):
            with self.subTest(source=source):
                self.assertEqual([operator for _, operator, _ in suppressed(source)], ["+"])

    def test_a_preprocessor_directive_between_an_arid_name_and_its_parenthesis_is_not_in_the_way(self) -> None:
        source = "int f() {\n  return LOG_INFO\n#line 7\n  (a + b) - c;\n}\n"
        self.assertEqual([operator for _, operator, _ in suppressed(source)], ["+"])

    def test_an_arid_name_that_is_not_called_suppresses_nothing(self) -> None:
        sources = (
            "auto log = &LOG_INFO; int c = a - b;\n",
            "LOG_INFO(a + b\n",
            # The name is the last thing in the source.
            "int c = a - b; auto log = &LOG_INFO",
        )
        for source in sources:
            with self.subTest(source=source):
                self.assertEqual(suppressed(source), [])
                self.assertEqual(suppressions(source, ARID).calls, ())

    def test_names_that_no_pattern_matches_suppress_nothing(self) -> None:
        self.assertEqual(suppressed("LOG_INFO(a + b); spdlog::info(c - d);\n", arid=("keep",)), [])


if __name__ == "__main__":
    unittest.main()
