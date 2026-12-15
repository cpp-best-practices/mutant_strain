import unittest

from mutant_strain.lexer import compiled, tokenize
from mutant_strain.lexer_engine import template_bracket_indices
from mutant_strain.streams import SHIFTS, stream_operators


def shifts(source: str) -> list[int]:
    """The columns of the `<<` and `>>` of `source` that are left as shifts."""
    tokens = compiled(tokenize(source))
    brackets = template_bracket_indices(tokens)
    streamed = stream_operators(tokens, brackets)
    return [
        token.column
        for index, token in enumerate(tokens)
        if token.text in SHIFTS and index not in brackets and token.offset not in streamed
    ]


class LiteralOperandTest(unittest.TestCase):
    def test_a_chain_that_a_string_is_written_in_is_stream_output(self) -> None:
        self.assertEqual(shifts('return out << "total " << count;'), [])

    def test_a_character_makes_a_chain_stream_output_as_well(self) -> None:
        self.assertEqual(shifts("return out << count << '\\n';"), [])

    def test_a_character_that_is_shifted_is_a_number(self) -> None:
        self.assertEqual(shifts("word = (' ' << 24) | ('+' << 16) | 'a' << shift;"), [13, 27, 40])

    def test_a_character_after_a_shift_is_written_whatever_the_chain_starts_with(self) -> None:
        self.assertEqual(shifts("return 'a' << b << 'c';"), [])

    def test_a_literal_in_another_argument_says_nothing_of_a_shift(self) -> None:
        self.assertEqual(shifts('print("%d", bits << 2);'), [18])

    def test_a_literal_inside_the_brackets_of_an_operand_says_nothing_of_the_chain(self) -> None:
        self.assertEqual(shifts('x = table["key"] << 2;'), [18])
        self.assertEqual(shifts('x = use(out << name("a"));'), [13])

    def test_an_operator_that_binds_less_tightly_ends_the_chain(self) -> None:
        for source, columns in {
            'ok = name == "x" && bits >> 2;': [26],
            'ok = bits >> 2 == 1 || name != "x";': [11],
            'mask = bits << 2 | "x"[0];': [13],
            'ok = bits >> size(2) == "x"[0];': [11],
            'value = flag ? "x"[0] : bits << 2;': [30],
        }.items():
            with self.subTest(source=source):
                self.assertEqual(shifts(source), columns)

    def test_the_address_of_an_object_is_an_operand_of_the_chain(self) -> None:
        self.assertEqual(shifts('return out << &object << "x";'), [])

    def test_an_address_after_another_unary_operator_is_an_operand_of_the_chain_as_well(self) -> None:
        self.assertEqual(shifts('return out << *&object << "x";'), [])

    def test_an_operator_that_a_source_starts_with_has_no_operand_before_it(self) -> None:
        self.assertEqual(shifts("&out << value"), [])

    def test_an_operator_after_template_arguments_has_an_operand_before_it(self) -> None:
        self.assertEqual(shifts('ok = "x" + name<T> && a << 2;'), [25])

    def test_template_arguments_are_part_of_an_operand(self) -> None:
        self.assertEqual(
            shifts('return out << static_cast<int>(value) << std::vector<std::pair<int, int>>() << "x";'), []
        )


class StatementTest(unittest.TestCase):
    def test_a_chain_that_is_a_statement_of_its_own_is_stream_output(self) -> None:
        for source in (
            "out << value;",
            "*sink << first << second;",
            "std::cin >> value;",
            "f(); out << value; g();",
            "void f() { out << value; }",
            "if (ready) out << value; else out << other;",
            "for (;;) out << value;",
            "if (ready) { f(); } out << value;",
        ):
            with self.subTest(source=source):
                self.assertEqual(shifts(source), [])

    def test_a_statement_ends_with_the_source_as_well(self) -> None:
        self.assertEqual(shifts("out << value"), [])

    def test_a_chain_after_a_label_is_a_statement(self) -> None:
        self.assertEqual(shifts("switch (x) { case 1: out << value; break; default: out << other; }"), [])

    def test_a_shift_whose_value_is_used_stays_a_shift(self) -> None:
        for source, columns in {
            "x = a << 2;": [7],
            "x += a >> 2;": [8],
            "return a << 2;": [10],
            "f(a << 2);": [5],
            "if (a << 2) { }": [7],
            "T x{a << 2};": [7],
            "switch (x) { case 1 << 3: break; }": [21],
            "x = flag ? a : b << 2;": [18],
            "a << 2, f();": [3],
        }.items():
            with self.subTest(source=source):
                self.assertEqual(shifts(source), columns)

    def test_the_last_value_of_conditional_expressions_is_no_statement(self) -> None:
        for source, columns in {
            # Each `:` belongs to a `?` that is still open, however they nest or follow each other.
            "x = a ? b ? c : d : e << 1;": [23],
            "x = a ? b : c ? d : e << 1;": [23],
            # An operator inside a conditional expression does not end it.
            "x = a ? b == c : d << 1;": [20],
        }.items():
            with self.subTest(source=source):
                self.assertEqual(shifts(source), columns)

    def test_a_label_ends_after_the_conditional_expression_that_is_its_value(self) -> None:
        self.assertEqual(shifts("switch (x) { case flag ? 1 : 2: out << value; }"), [])

    def test_a_chain_whose_value_a_conditional_expression_tests_is_no_statement_of_its_own(self) -> None:
        self.assertEqual(shifts("flags << 2 ? set() : clear();"), [7])

    def test_a_closing_bracket_that_nothing_opened_closes_nothing(self) -> None:
        # One branch of the preprocessor may have opened it.
        self.assertEqual(shifts(") out << value; x = a << 2);"), [23])

    def test_a_shift_of_what_braces_initialize_stays_a_shift(self) -> None:
        self.assertEqual(shifts("x = U{1} << count;"), [10])
        self.assertEqual(shifts("f(); x = U{1} << count;"), [15])


if __name__ == "__main__":
    unittest.main()
