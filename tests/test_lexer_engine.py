import unittest

from mutant_strain.mutators import generate_mutants

from .tools import OPERATORS_ONLY


def summary(source: str) -> list[tuple[str, str, str]]:
    mutants = generate_mutants("f.cpp", source, operators=OPERATORS_ONLY)
    return [(mutant.operator, mutant.original, mutant.replacement) for mutant in mutants]


AND = ("lcr", "&&", "||")
OR = ("lcr", "||", "&&")
PRODUCT = ("aor", "*", "/")
INCREMENT = ("uor", "++", "--")
DECREMENT = ("uor", "--", "++")
NOT = ("uod", "!", "!!")
NEGATIVE = ("uod", "-", "+")
DIFFERENCE = ("aor", "-", "+")
GREATER = [("ror", ">", ">="), ("ror", ">", "<=")]
LESS = [("ror", "<", "<="), ("ror", "<", ">=")]


class OperandTest(unittest.TestCase):
    """The lexer engine takes for an operator what stands between two operands."""

    def test_a_type_keyword_is_no_left_operand(self) -> None:
        self.assertEqual(summary("void f() { each([](auto&& item, const int&& count) {}); }"), [])

    def test_the_first_token_of_a_source_has_no_left_operand(self) -> None:
        self.assertEqual(summary("&& a == b"), [("ror", "==", "!=")])

    def test_what_closes_a_bracket_or_separates_is_no_right_operand(self) -> None:
        source = (
            "void f() { x = (Node*)p; std::function<void(Node*, Node*)> h; z = static_cast<Node*>(p); int a[b *]; }"
        )
        self.assertEqual(summary(source), [])

    def test_the_end_of_a_statement_a_body_or_the_source_is_no_right_operand(self) -> None:
        self.assertEqual(summary("auto next() -> Node*; auto data() const -> const Node* { return p; } a *"), [])

    def test_the_end_of_a_source_among_arguments_is_no_right_operand(self) -> None:
        self.assertEqual(summary("void f() { g(a *"), [])

    def test_an_operator_that_is_an_argument_of_its_own_is_mutated(self) -> None:
        self.assertEqual(summary("void f() { CHECK_OP(a, b, <); CHECK(>, a, b); }"), [*LESS, *GREATER])

    def test_an_assignment_or_a_member_is_no_right_operand(self) -> None:
        self.assertEqual(summary("void f() { g([](Node* = nullptr) {}, a * .b, c * ->d); }"), [])

    def test_a_unary_operator_or_a_bracket_starts_a_right_operand(self) -> None:
        source = (
            "void f() { g(a * -b, c * +d, e && !h, i && ~j, k * (l), m * *n, o * ++p, q * --r, s && ::t, "
            "u && [&] { return v; }(), w * &x); }"
        )
        self.assertEqual(
            summary(source),
            [PRODUCT, NEGATIVE, PRODUCT, AND, NOT, AND, PRODUCT, PRODUCT]
            + [PRODUCT, INCREMENT, PRODUCT, DECREMENT, AND, AND, PRODUCT],
        )

    def test_an_increment_after_its_operand_ends_a_left_operand(self) -> None:
        source = "void f() { g(a++ * b, c-- * d, e[0]++ * h, (i)-- * j); }"
        self.assertEqual(
            summary(source), [INCREMENT, PRODUCT, DECREMENT, PRODUCT, INCREMENT, PRODUCT, DECREMENT, PRODUCT]
        )

    def test_an_increment_before_its_operand_ends_no_left_operand(self) -> None:
        # After `++` comes its operand, so the `*` is the unary one of `*p`: `g(++ *p)`.
        self.assertEqual(summary("void f() { g(++ *p, a, -- *q); ++ *r; }"), [INCREMENT, DECREMENT, INCREMENT])

    def test_an_increment_after_the_operand_that_the_source_starts_with_ends_a_left_operand(self) -> None:
        self.assertEqual(summary("a++ * b"), [INCREMENT, PRODUCT])

    def test_an_increment_that_the_source_starts_with_ends_no_left_operand(self) -> None:
        self.assertEqual(summary("++ *p"), [INCREMENT])

    def test_a_minus_that_no_operand_stands_before_negates(self) -> None:
        source = "-a; b = -c; f(-d, (-e), g[-h]); return -i; j = k ? -l : -m; n = o * -p; case -q: r = s - -t;"
        self.assertEqual(
            summary(source),
            [NEGATIVE] * 8 + [("aor", "*", "/"), NEGATIVE, NEGATIVE, DIFFERENCE, NEGATIVE],
        )

    def test_a_minus_that_the_source_starts_with_negates(self) -> None:
        self.assertEqual(summary("-a * b"), [NEGATIVE, PRODUCT])

    def test_a_minus_after_the_operand_that_the_source_starts_with_subtracts(self) -> None:
        self.assertEqual(summary("a - b"), [DIFFERENCE])

    def test_a_minus_after_an_operand_subtracts(self) -> None:
        self.assertEqual(
            summary("a = b - c; d = e() - f[1] - 2; g = h++ - i;"), [DIFFERENCE] * 3 + [INCREMENT, DIFFERENCE]
        )

    def test_a_negation_needs_an_operand_after_it(self) -> None:
        # A macro puts the operator that is its argument between operands, or before one: nothing says which.
        self.assertEqual(summary("CHECK_OP(a, b, -); UNARY(!); UNARY(-, c);"), [])

    def test_every_not_negates(self) -> None:
        self.assertEqual(summary("if (!a && !f(b)) c = !(d < e);"), [NOT, AND, NOT, NOT, *LESS])

    def test_an_increment_that_starts_the_statement_after_a_condition_is_mutated(self) -> None:
        # There a `*` is the unary one of `*out = 1`, and no product; a `++` is itself wherever it stands.
        source = "void f() { if (a) ++b; while (c) --d; for (;;) ++e; if (g) *h = 1; }"
        self.assertEqual(summary(source), [INCREMENT, DECREMENT, INCREMENT])

    def test_a_literal_or_what_a_subscript_ends_is_a_left_operand(self) -> None:
        self.assertEqual(summary("int f() { g(2 * a, b[0] * c, 'd' * e); }"), [PRODUCT, PRODUCT, PRODUCT])

    def test_a_literal_is_a_right_operand(self) -> None:
        self.assertEqual(summary("void f() { g(a * 2, b && 'c', d && \"e\"); }"), [PRODUCT, AND, AND])

    def test_the_dots_after_a_type_declare_a_pack(self) -> None:
        self.assertEqual(summary("void f() { each([](Item&&... items) {}); }"), [])

    def test_the_dots_of_a_fold_expression_stand_for_operands(self) -> None:
        source = "template <typename... T> bool all(T... items) { return (items && ...) || (... && items); }"
        self.assertEqual(summary(source), [AND, OR, AND])


class TemplateKeywordTest(unittest.TestCase):
    """After `template` and the cast keywords `<` opens template arguments, whatever they hold."""

    def test_a_default_template_argument_does_not_make_the_brackets_comparisons(self) -> None:
        self.assertEqual(summary("template <typename T = int, typename U = T> void f();"), [])

    def test_a_comparison_in_parentheses_among_template_parameters_is_mutated(self) -> None:
        self.assertEqual(
            summary("template <typename T, bool B = (a > b)> struct S; bool c = d < e;"), [*GREATER, *LESS]
        )

    def test_the_brackets_of_a_cast_to_a_reference_are_no_comparisons(self) -> None:
        source = "void f() { g(static_cast<T&&>(a), dynamic_cast<D<X&&>*>(b), const_cast<V<W&&>>(c), reinterpret_cast<U&&>(d)); }"
        self.assertEqual(summary(source), [])

    def test_the_arguments_of_a_cast_can_hold_parentheses_in_parentheses(self) -> None:
        self.assertEqual(summary("auto y = static_cast<decltype(f(a))>(x);"), [])

    def test_template_arguments_that_never_close_end_with_the_statement(self) -> None:
        self.assertEqual(summary("template < a; bool b = c > d;"), GREATER)

    def test_template_arguments_end_where_a_bracket_around_them_closes(self) -> None:
        self.assertEqual(summary("void f() { g(static_cast<T); bool b = c > d; }"), GREATER)


class TemplateBracketTest(unittest.TestCase):
    """After any other name, `<` opens template arguments only if nothing but names and types stands in them."""

    def test_a_bracket_that_is_the_first_token_opens_no_template_arguments(self) -> None:
        self.assertEqual(summary("< a > b"), GREATER)

    def test_a_bracket_after_a_number_or_a_parenthesis_opens_no_template_arguments(self) -> None:
        self.assertEqual(summary("bool r = f(0 < a, b > c);"), [*LESS, *GREATER])
        self.assertEqual(summary("bool r = f(g(x) < a, b > c);"), [*LESS, *GREATER])

    def test_the_symbol_of_an_operator_function_opens_no_template_arguments(self) -> None:
        self.assertEqual(summary("bool r = x.operator<(a) > c;"), GREATER)

    def test_template_arguments_are_found_after_a_bracket_that_opens_none(self) -> None:
        self.assertEqual(summary("bool r = 0 < a; Pair<int, int> p;"), LESS)

    def test_a_comparison_right_after_template_arguments_is_mutated(self) -> None:
        self.assertEqual(summary("bool many = std::rank_v<T> > 1;"), GREATER)

    def test_template_arguments_can_end_a_source(self) -> None:
        self.assertEqual(summary("Pair<int, int>"), [])

    def test_a_literal_between_two_brackets_makes_them_comparisons(self) -> None:
        source = "bool r = f(c < 'a', d > 0); bool s = f(c < \"a\", d > e);"
        self.assertEqual(summary(source), [*LESS, *GREATER, *LESS, *GREATER])


if __name__ == "__main__":
    unittest.main()
