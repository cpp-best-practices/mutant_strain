import unittest
from collections.abc import Sequence

from mutant_strain.config import DEFAULT_ASSERTIONS
from mutant_strain.mutators import Mutant, Suppressions, apply_mutant, generate_mutants, mutants_at, suppressions
from mutant_strain.operator_sites import OperatorSite
from mutant_strain.replacements import EFFECTIVENESS, OPERATOR_CLASSES

from .tools import OPERATORS_ONLY


def summary(source: str) -> list[tuple[str, str, str]]:
    mutants = generate_mutants("f.cpp", source, operators=OPERATORS_ONLY)
    return [(mutant.operator, mutant.original, mutant.replacement) for mutant in mutants]


class GenerateMutantsTest(unittest.TestCase):
    def test_relational_operator_replacement(self) -> None:
        self.assertEqual(summary("bool f(int a, int b) { return a < b; }"), [("ror", "<", "<="), ("ror", "<", ">=")])

    def test_a_mutant_is_in_the_file_that_its_source_is_given_as(self) -> None:
        [mutant] = generate_mutants("src/sum.cpp", "r = a + b;")
        self.assertEqual((mutant.file, mutant.line, mutant.column), ("src/sum.cpp", 1, 7))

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

    def test_the_remainder_assignment_is_replaced_as_the_remainder_is(self) -> None:
        self.assertEqual(summary("a %= 2;"), [("asr", "%=", "*=")])

    def test_bitwise_operator_replacement(self) -> None:
        self.assertEqual(summary("r = a & b | c ^ d;"), [("bor", "&", "|"), ("bor", "|", "&"), ("bor", "^", "&")])

    def test_shift_operator_replacement(self) -> None:
        self.assertEqual(summary("r = a << b >> c;"), [("sor", "<<", ">>"), ("sor", ">>", "<<")])

    def test_what_is_written_to_a_stream_or_read_from_one_is_not_shifted(self) -> None:
        self.assertEqual(summary('out << "total " << count; in >> value; mask = bits << 2;'), [("sor", "<<", ">>")])

    def test_template_arguments_in_what_is_written_to_a_stream_are_not_in_the_way(self) -> None:
        self.assertEqual(summary('return out << std::map<int, int>() << "x";'), [])

    def test_a_sum_with_a_string_literal_is_not_mutated(self) -> None:
        # A string has no `-`: the mutant would never compile.
        self.assertEqual(summary('s = "a " + name; t = name + "b"; u += "c"; v = w + x;'), [("aor", "+", "-")])

    def test_a_literal_with_a_prefix_a_raw_one_and_one_in_parts_are_string_literals_too(self) -> None:
        self.assertEqual(summary('s = u8"a" + n; t = n + L"b"; u = R"(c)" + n; w = n + "e" "f";'), [])

    def test_a_comment_between_the_operator_and_the_literal_is_not_in_the_way(self) -> None:
        self.assertEqual(summary('s = a + /* the unit */ "b"; t = "c" // the name\n + d;'), [])

    def test_arithmetic_with_a_character_is_mutated(self) -> None:
        self.assertEqual(summary("d = c - '0'; e += 'a';"), [("aor", "-", "+"), ("asr", "+=", "-=")])

    def test_a_string_literal_that_is_no_operand_of_the_sum_is_not_in_the_way(self) -> None:
        self.assertEqual(summary('n = size("ab") + 1; m = a + f("x");'), [("aor", "+", "-"), ("aor", "+", "-")])

    def test_a_comparison_with_a_string_literal_is_mutated(self) -> None:
        self.assertEqual(
            summary('b = name == "x" && "y" != name;'), [("ror", "==", "!="), ("lcr", "&&", "||"), ("ror", "!=", "==")]
        )

    def test_bitwise_and_shift_assignment_replacement(self) -> None:
        self.assertEqual(
            summary("a &= 1; b |= 2; c ^= 3; d <<= 4; e >>= 5;"),
            [
                ("bsr", "&=", "|="),
                ("bsr", "|=", "&="),
                ("bsr", "^=", "&="),
                ("bsr", "<<=", ">>="),
                ("bsr", ">>=", "<<="),
            ],
        )

    def test_increment_and_decrement_replacement(self) -> None:
        self.assertEqual(
            summary("++a; b--; c = d++ + --e;"),
            [("uor", "++", "--"), ("uor", "--", "++"), ("uor", "++", "--"), ("aor", "+", "-"), ("uor", "--", "++")],
        )

    def test_an_increment_that_a_class_declares_or_that_is_called_by_its_name_is_not_mutated(self) -> None:
        self.assertEqual(summary("T& operator++(); T operator--(int) { return *this; } it.operator++();"), [])

    def test_a_negation_is_replaced_by_what_leaves_its_operand_as_it_is(self) -> None:
        self.assertEqual(
            summary("return !ok; x = -y; z = a - -b;"),
            [("uod", "!", "!!"), ("uod", "-", "+"), ("aor", "-", "+"), ("uod", "-", "+")],
        )

    def test_the_sign_of_a_number_belongs_to_the_number(self) -> None:
        self.assertEqual(summary("return -1; z = (-2.5); case -3: break; w = {-4, -0x5u};"), [])

    def test_a_negation_that_a_class_declares_or_that_is_called_by_its_name_is_not_mutated(self) -> None:
        self.assertEqual(summary("bool operator!() const; T operator-() const; it.operator!(); it.operator-();"), [])

    def test_other_unary_operators_are_not_mutated(self) -> None:
        self.assertEqual(summary("y = *p; z = +x; w = ~bits;"), [])

    def test_a_negation_and_a_subtraction_are_of_two_classes(self) -> None:
        source = "x = -a - b;"
        for operators, columns in ((("uod",), [5]), (("aor",), [8]), (("uod", "aor"), [5, 8])):
            with self.subTest(operators=operators):
                mutants = generate_mutants("f.cpp", source, operators=operators)
                self.assertEqual([mutant.column for mutant in mutants], columns)

    def test_the_address_of_an_object_is_not_mutated(self) -> None:
        self.assertEqual(summary("p = &x; f(&y, &z); return &w; q = (&v);"), [])

    def test_a_reference_is_not_mutated(self) -> None:
        self.assertEqual(summary("int f(const T& a, T &b) { T& c = b; return 0; }"), [])

    def test_template_brackets_are_not_mutated(self) -> None:
        source = "std::vector<std::pair<int, long>> v; auto n = static_cast<int>(x); template <typename T> void g();"
        self.assertEqual(summary(source), [])

    def test_comparison_that_looks_like_a_template_start_is_mutated(self) -> None:
        self.assertEqual(summary("for (i = 0; i < n; i += 2) {}")[:2], [("ror", "<", "<="), ("ror", "<", ">=")])

    def test_the_step_of_a_loop_is_mutated_like_any_other(self) -> None:
        self.assertEqual(summary("for (i = 0; n; ++i) {} while (n--) {}"), [("uor", "++", "--"), ("uor", "--", "++")])

    def test_comparison_with_call_is_mutated(self) -> None:
        self.assertEqual(len(summary("if (i < v.size()) {}")), 2)

    def test_operator_overload_names_are_not_mutated(self) -> None:
        self.assertEqual(summary("bool operator<(const T &) const; bool operator==(const T &) const;"), [])

    def test_line_filter(self) -> None:
        mutants = generate_mutants("f.cpp", "a + b;\nc - d;\n", lines={2})
        self.assertEqual([(mutant.line, mutant.original) for mutant in mutants], [(2, "-")])

    def test_only_the_classes_that_are_asked_for_are_mutated(self) -> None:
        mutants = generate_mutants("f.cpp", "a < b && c + d;", operators=("aor", "ror"))
        self.assertEqual(
            [(mutant.operator, mutant.replacement) for mutant in mutants], [("ror", "<="), ("ror", ">="), ("aor", "-")]
        )

    def test_a_class_that_is_left_out_takes_no_place_among_the_mutants_of_a_line(self) -> None:
        mutants = generate_mutants("f.cpp", "a < b && c + d;", max_per_line=2, operators=("lcr", "aor"))
        self.assertEqual([(mutant.operator, mutant.replacement) for mutant in mutants], [("lcr", "||"), ("aor", "-")])

    def test_a_site_that_no_class_replaces_has_no_mutant_and_those_after_it_still_do(self) -> None:
        sites = [OperatorSite("~", 1, 1, 0, negates=True), OperatorSite("+", 1, 5, 4)]
        self.assertEqual([mutant.replacement for mutant in mutants_at("f.cpp", sites)], ["-"])

    def test_a_source_in_c_has_the_mutants_of_c(self) -> None:
        [mutant] = generate_mutants("f.c", "char *f(char *s) { return s; }", operators=("rvr",))
        self.assertEqual(mutant.replacement, "((void)(s), (void *)0)")

    def test_locations(self) -> None:
        mutant = generate_mutants("f.cpp", "int x;\n  y == z;")[0]
        self.assertEqual((mutant.line, mutant.column, mutant.end_column, mutant.offset), (2, 5, 7, 11))

    def test_where_max_per_line_leaves_mutants_out_those_of_the_most_effective_classes_stay(self) -> None:
        mutants = generate_mutants("f.cpp", "c + d < e;", max_per_line=2, operators=("aor", "ror"))
        self.assertEqual([(mutant.operator, mutant.replacement) for mutant in mutants], [("ror", "<="), ("ror", ">=")])

    def test_a_skipped_statement_stays_before_an_arithmetic_operator_in_it(self) -> None:
        [mutant] = generate_mutants("f.cpp", "void f() { total = c + d; }", max_per_line=1, operators=("aor", "sdl"))
        self.assertEqual(mutant.operator, "sdl")

    def test_of_classes_of_one_rank_the_mutants_of_operators_stay_before_those_of_statements(self) -> None:
        [mutant] = generate_mutants("f.cpp", "void f() { ok = a < b; }", max_per_line=1, operators=("ror", "sdl"))
        self.assertEqual((mutant.operator, mutant.replacement), ("ror", "<="))

    def test_max_per_line(self) -> None:
        mutants = generate_mutants("f.cpp", "a < b && c < d;\ne + f;", max_per_line=2)
        self.assertEqual([(mutant.line, mutant.replacement) for mutant in mutants], [(1, "<="), (1, ">="), (2, "-")])


class EffectivenessTest(unittest.TestCase):
    def test_each_class_has_one_rank(self) -> None:
        ranked = [operator_class for rank in EFFECTIVENESS for operator_class in rank]
        self.assertCountEqual(ranked, OPERATOR_CLASSES)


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
        mutant = generate_mutants("f.cpp", source, operators=OPERATORS_ONLY)[0]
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


def suppressed(
    source: str, arid: tuple[str, ...] = ARID, operators: tuple[str, ...] = OPERATORS_ONLY
) -> list[tuple[int, str, str]]:
    """Each operator of `source` that is suppressed, with why, as (line, operator, reason)."""
    where = suppressions(source, arid)
    mutants = generate_mutants("f.cpp", source, operators=operators)
    reasons = {(mutant.line, mutant.original): where.reason(mutant) for mutant in mutants}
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

    def test_skipping_an_arid_call_is_suppressed(self) -> None:
        self.assertEqual(
            suppressed(CALLS, operators=("sdl",)),
            [
                (4, 'LOG_INFO("sum", a + b);', "inside a call that an arid pattern matches"),
                (5, 'LOG_INFO("equal");', "inside a call that an arid pattern matches"),
            ],
        )

    def test_the_calls_inside_an_arid_call_are_part_of_it(self) -> None:
        source = 'spdlog::info("{} {}", f(a + b), (c - d)); keep(e * g);\n'
        self.assertEqual([(line, operator) for line, operator, _ in suppressed(source)], [(1, "+"), (1, "-")])

    def test_what_is_streamed_into_an_arid_call_or_name_is_part_of_it_up_to_the_end_of_the_statement(self) -> None:
        for source, operators in {
            'LOG_STREAM(INFO) << "sum " << a + b; int c = a - b;\n': ["+"],
            "std::cerr << a + b\n          << '!'; int c = a - b;\n": ["+"],
            "if (a > b) { LOG_STREAM(INFO) << a + b; } int c = a - b;\n": ["+"],
            # The statement ends where the bracket around it closes, or with the source. Between brackets nothing
            # tells the `<<` from a shift, so it is one more operator that is suppressed.
            "use(std::cerr << a + b) - c;\n": ["<<", "+"],
            "std::cerr << a + b": ["+"],
        }.items():
            with self.subTest(source=source):
                self.assertEqual([operator for _, operator, _ in suppressed(source)], operators)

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


def asserted(source: str, assertions: tuple[str, ...], arid: tuple[str, ...] = ()) -> list[tuple[int, str, str]]:
    """Each operator of `source` that lies in the call of an assertion macro, as (line, operator, macro)."""
    where = suppressions(source, arid, assertions)
    names = {(mutant.line, mutant.original): where.assertion(mutant) for mutant in generate_mutants("f.cpp", source)}
    return [(line, operator, name) for (line, operator), name in names.items() if name is not None]


class AssertionsTest(unittest.TestCase):
    """A mutant in the call of an assertion macro is not suppressed: it is told apart, by the name of the macro."""

    def test_what_is_between_the_parentheses_of_an_assertion_lies_in_it_and_nothing_else_on_its_lines(self) -> None:
        self.assertEqual(
            asserted(CALLS, ("*ASSERT*",)), [(2, ">", "MY_ASSERT"), (2, "&&", "MY_ASSERT"), (3, "<", "MY_ASSERT")]
        )

    def test_a_mutant_in_an_assertion_is_not_suppressed(self) -> None:
        self.assertEqual(suppressed(CALLS, arid=()), [])
        where = suppressions(CALLS, (), ("*ASSERT*",))
        self.assertEqual({where.reason(mutant) for mutant in generate_mutants("f.cpp", CALLS)}, {None})

    def test_an_assertion_spans_from_its_first_offset_up_to_the_one_after_its_last(self) -> None:
        where = Suppressions(assertions=((40, 50, "assert"),))
        names = {
            offset: where.assertion(Mutant("src/a.cpp", 3, 7, offset, "ror", "<", "<=")) for offset in range(39, 51)
        }
        self.assertEqual(names, {39: None, **dict.fromkeys(range(40, 50), "assert"), 50: None})

    def test_each_assertion_is_known_by_the_name_that_is_called(self) -> None:
        source = "assert(a > 0); JSON_ASSERT(b < 1); keep(c == d); DCHECK(e != g) << h + i;\n"
        self.assertEqual(
            asserted(source, ("assert", "*_ASSERT", "DCHECK")),
            [(1, ">", "assert"), (1, "<", "JSON_ASSERT"), (1, "!=", "DCHECK"), (1, "+", "DCHECK")],
        )

    def test_what_is_streamed_into_an_assertion_that_the_source_ends_in_lies_in_it(self) -> None:
        self.assertEqual(asserted("DCHECK(a != b) << c + d", ("DCHECK",)), [(1, "!=", "DCHECK"), (1, "+", "DCHECK")])

    def test_a_pattern_matches_the_whole_name_in_its_own_case(self) -> None:
        self.assertEqual(
            asserted("assertion(a > 0); Assert(b < 1); MY_ASSERT(c == d);\n", ("assert", "*ASSERT")),
            [(1, "==", "MY_ASSERT")],
        )

    def test_the_default_patterns_match_the_assertion_macros_of_the_projects_that_were_measured(self) -> None:
        names = ("assert", "Assert", "TIXMLASSERT", "DOUBLE_CONVERSION_ASSERT", "JSON_ASSERT_MESSAGE", "FMT_ASSERT")
        for name in (*names, "CHECK", "DCHECK", "RTC_CHECK", "ABSL_DCHECK", "Expects", "Ensures", "GSL_EXPECTS"):
            with self.subTest(name=name):
                self.assertEqual(asserted(f"{name}(a < b);\n", DEFAULT_ASSERTIONS), [(1, "<", name)])

    def test_the_default_patterns_leave_the_names_that_only_look_like_an_assertion(self) -> None:
        # `static_assert` is the compiler's: no test runs it. The others compute something.
        for name in ("static_assert", "assertion", "checked", "deflateStateCheck", "CHECKSUM", "expects", "ensure"):
            with self.subTest(name=name):
                self.assertEqual(asserted(f"{name}(a < b);\n", DEFAULT_ASSERTIONS), [])

    def test_without_a_pattern_nothing_is_an_assertion(self) -> None:
        self.assertEqual(asserted(CALLS, ()), [])
        self.assertEqual(suppressions(CALLS, ARID).assertions, ())

    def test_a_call_that_is_arid_as_well_is_suppressed(self) -> None:
        self.assertEqual([line for line, _, _ in suppressed(CALLS, arid=("MY_ASSERT",))], [2, 2, 3])

    def test_an_assertion_macro_that_is_not_called_is_no_assertion(self) -> None:
        self.assertEqual(asserted("#define MY_ASSERT assert\nint MY_ASSERT = a + b;\n", ("*ASSERT*",)), [])


if __name__ == "__main__":
    unittest.main()


class DecisionsTest(unittest.TestCase):
    """How many decisions each line holds: what a compiler turns into a branch that the tests can take both ways."""

    def decisions(self, source: str, assertions: Sequence[str] = ()) -> dict[int, int]:
        return dict(suppressions(source, (), assertions).decisions)

    def test_a_condition_a_loop_a_switch_and_a_short_circuit_are_each_a_decision(self) -> None:
        source = (
            "if (a) b();\nwhile (a) b();\nfor (;a;) b();\nswitch (a) {}\nc = a ? b : d;\nc = a && b;\nc = a || b;\n"
        )
        self.assertEqual(self.decisions(source), dict.fromkeys(range(1, 8), 1))

    def test_the_decisions_of_a_line_add_up(self) -> None:
        self.assertEqual(self.decisions("x = 1;\nif (a && b || c) d = e ? f : g;\n"), {2: 4})

    def test_a_line_without_a_decision_holds_none(self) -> None:
        where = suppressions("int x = a + b;\nif (x) y();\n", ())
        self.assertEqual([where.decisions_on(line) for line in (1, 2, 3)], [0, 1, 0])

    def test_a_source_that_was_not_read_holds_none(self) -> None:
        self.assertEqual(Suppressions().decisions_on(1), 0)

    def test_what_a_comment_a_literal_or_a_directive_says_is_no_decision(self) -> None:
        source = (
            "// if (a && b)\n"
            'const char* s = "a || b ? c : d";\n'
            "char c = '?';\n"
            "#if defined(A) && defined(B)\n"
            "#endif\n"
            "int iffy = whiled + forth;\n"
        )
        self.assertEqual(self.decisions(source), {})

    def test_the_call_of_an_assertion_is_a_decision_of_the_line_where_it_starts(self) -> None:
        source = "f();\nx = 1; MY_ASSERT(a > 0);\nkeep(a > 0);\n"
        self.assertEqual(self.decisions(source, ("*ASSERT*",)), {2: 1})

    def test_a_decision_inside_the_call_of_an_assertion_counts_for_the_line_where_the_call_starts(self) -> None:
        # A compiler gives all the code of the call of a macro the line of its name.
        source = "f();\nMY_ASSERT(a > 0\n          || b > 0);\nif (c) d();\n"
        self.assertEqual(self.decisions(source, ("*ASSERT*",)), {2: 2, 4: 1})

    def test_without_its_pattern_the_decisions_in_such_a_call_stay_on_their_lines(self) -> None:
        self.assertEqual(self.decisions("f();\nMY_ASSERT(a > 0\n          || b > 0);\n"), {3: 1})

    def test_what_comes_before_and_after_the_call_on_its_lines_is_outside_it(self) -> None:
        source = "if (a) MY_ASSERT(b\n  && c); if (d) e();\n"
        self.assertEqual(self.decisions(source, ("*ASSERT*",)), {1: 3, 2: 1})

    def test_what_stands_right_after_the_parenthesis_that_closes_the_call_is_outside_it(self) -> None:
        self.assertEqual(self.decisions("x = MY_ASSERT(a\n  )&& b;\n", ("*ASSERT*",)), {1: 1, 2: 1})

    def test_each_of_several_assertions_holds_what_is_inside_its_own_call(self) -> None:
        source = "assert(a &&\n  b); x = c || d;\ny = 2;\nassert(e\n  || f\n  || g);\nwhile (h) i();\n"
        self.assertEqual(self.decisions(source, ("assert",)), {1: 2, 2: 1, 4: 3, 7: 1})
