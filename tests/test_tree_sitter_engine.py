"""The tree-sitter engine where C++ cannot be parsed without knowing the types, and the parser picks a reading.

Each of these sources is the shape of a line of fmt, double-conversion or zlib that the engine got wrong.
"""

import unittest
from unittest import mock

from mutant_strain import lexer_engine, tree_sitter_engine

UNSIGNED_COMPARED = """int max_size();
int pick(int id, const int* args) {
    if (unsigned(id) < unsigned(max_size())) return args[id];
    return 0;
}
"""
BETWEEN_INFINITIES = """bool isnan(double);
bool finite(double value, double inf) {
    return !isnan(value) && value < inf && value > -inf;
}
"""
CONSTRUCTOR_AFTER_A_MACRO = """#define CONSTEXPR20 constexpr
namespace detail { template <typename T> struct buffer { explicit buffer(void (*)(buffer&)); }; }
template <typename T> struct memory_buffer : detail::buffer<T> {
    static void grow(detail::buffer<T>&);
    CONSTEXPR20 memory_buffer(memory_buffer&& other) noexcept
        : detail::buffer<T>(grow) {
    }
};
"""

# From spdlog: after a constructor with three initializers behind a macro, the parser places nothing of the next line.
METHOD_AFTER_A_CONSTRUCTOR_AFTER_A_MACRO = """struct source_loc {
    CONSTEXPR source_loc(const char *filename_in, int line_in, const char *funcname_in)
        : filename{filename_in},
          line{line_in},
          funcname{funcname_in} {}
    CONSTEXPR bool empty() const NOEXCEPT { return line <= 0; }
};
"""


SMALLER = "int smaller(int id, int size) {\n    if (unsigned(id) < unsigned(size)) return 1;\n    return 0;\n}\n"
LARGER = SMALLER.replace("smaller", "larger").replace("<", ">")
INSIDE = "bool inside(double value, double inf) { return value < inf && value > -inf; }\n"
BETWEEN = "bool between(double low, double value, double high) { return low < value && value > -high; }\n"


CLASS_AFTER_A_MACRO = """class API Exception : public std::runtime_error {
 public:
  Exception(const Mark& mark_, const std::string& msg_)
      : std::runtime_error(build_what(mark_, msg_)), mark(mark_), msg(msg_) {}
  int low() const { return mark.line & 0xff; }
};
"""


def sites(source: str) -> list[str]:
    """Where the engine reads each operator of `source`: `3:9 -` between two operands, `3:9 -x` where it negates one."""
    found = tree_sitter_engine.operator_sites(source)
    return [f"{site.line}:{site.column} {site.text}{'x' if site.negates else ''}" for site in found]


@unittest.skipUnless(tree_sitter_engine.unavailable() is None, "needs the tree-sitter and tree-sitter-cpp packages")
class UnplacedTokenTest(unittest.TestCase):
    """A token that the parser could not place is an operator when the lexer reads one there."""

    def test_a_comparison_of_two_casts_that_reads_as_a_declaration_is_a_site(self) -> None:
        self.assertEqual(sites(UNSIGNED_COMPARED), ["3:22 <"])

    def test_an_operator_that_the_parser_split_in_two_is_one_site(self) -> None:
        source = "int f(int id, int limit) {\n  if (unsigned(id) >= limit) return 1;\n  return 0;\n}\n"
        self.assertEqual(sites(source), ["2:20 >="])

    def test_a_declarator_that_the_parser_could_not_place_is_no_site(self) -> None:
        self.assertEqual(sites("void write(const int FAR *, int);\n"), [])

    def test_a_template_bracket_that_the_parser_could_not_place_is_no_site(self) -> None:
        self.assertEqual(sites("EXPORT template <typename T> void f(T);\n"), [])

    def test_the_site_is_where_the_characters_put_it_and_not_the_bytes(self) -> None:
        source = UNSIGNED_COMPARED.replace("    if", '    const char* s = "é"; if')
        self.assertEqual(sites(source), ["3:43 <"])

    def test_the_operators_that_the_parser_placed_beside_it_are_sites_as_before(self) -> None:
        source = UNSIGNED_COMPARED.replace("return 0;", "return id + 1;")
        self.assertEqual(sites(source), ["3:22 <", "4:15 +"])

    def test_each_place_where_the_parser_could_not_place_a_token_is_looked_at(self) -> None:
        self.assertEqual(sites(SMALLER + LARGER), ["2:22 <", "6:22 >"])

    def test_a_token_that_is_no_text_is_no_site_and_no_error(self) -> None:
        # A byte that is not UTF-8 reaches the engine as a lone surrogate.
        self.assertEqual(sites("void f() { \udcff unsigned(a) < unsigned(b); }\n"), ["1:26 <"])
        # A loose comment starts as the operator `/` does, so the lexer is asked about it.
        self.assertEqual(sites("int f(int a, int b) { return a + b; }\n} /* \udcff */ }\n"), ["1:32 +"])

    def test_an_operator_that_only_the_parser_reads_is_a_site_where_the_parser_placed_everything(self) -> None:
        # The lexer takes no `}` for the end of an operand. It is asked only where the tree shows a guess.
        self.assertEqual(sites("int f() { return Size{1} * b; }\n"), ["1:26 *"])


@unittest.skipUnless(tree_sitter_engine.unavailable() is None, "needs the tree-sitter and tree-sitter-cpp packages")
class OneOperandTest(unittest.TestCase):
    """Of the operators before their one operand, those that negate it are sites."""

    def test_an_operator_that_negates_its_operand_is_a_site(self) -> None:
        self.assertEqual(sites("int f(int x, bool ok) { return !ok * -x; }"), ["1:32 !x", "1:36 *", "1:38 -x"])

    def test_an_operator_that_gives_its_operand_or_its_complement_is_no_site(self) -> None:
        self.assertEqual(sites("int f(int x) { return +x * ~x; }"), ["1:26 *"])


@unittest.skipUnless(tree_sitter_engine.unavailable() is None, "needs the tree-sitter and tree-sitter-cpp packages")
class TemplateArgumentsTest(unittest.TestCase):
    """`a < b && c > d` reads as `a<b && c>` and `d`: a template name with its arguments, and what follows it."""

    def test_only_a_source_whose_tree_shows_a_guess_is_read_a_second_time(self) -> None:
        # The lexer takes about as long as the parser, and most sources need no second reading.
        with mock.patch.object(lexer_engine, "operator_sites", wraps=lexer_engine.operator_sites) as second_reading:
            self.assertEqual(sites("int sum(int a, int b) { return a + b; }\n"), ["1:34 +"])
            second_reading.assert_not_called()
            self.assertEqual(sites(SMALLER), ["2:22 <"])
            second_reading.assert_called_once_with(SMALLER)

    def test_a_loose_operator_of_two_characters_is_a_site(self) -> None:
        self.assertEqual(sites(METHOD_AFTER_A_CONSTRUCTOR_AFTER_A_MACRO), ["6:57 <="])

    def test_a_loose_token_that_can_start_no_operator_does_not_send_the_source_to_the_lexer(self) -> None:
        # An export macro before a declaration leaves the type after it loose, in most headers of a library.
        source = "API_EXPORT int sum(int a, int b) { return a + b; }\n"
        with mock.patch.object(lexer_engine, "operator_sites", wraps=lexer_engine.operator_sites) as second_reading:
            self.assertEqual(sites(source), [f"1:{source.index('+') + 1} +"])
            second_reading.assert_not_called()

    def test_two_comparisons_are_sites_and_the_sign_after_them_negates(self) -> None:
        # The parser reads what `-inf` is subtracted from. The lexer reads a negation there, and is the one to say.
        self.assertEqual(sites(BETWEEN_INFINITIES), ["3:12 !x", "3:26 &&", "3:35 <", "3:41 &&", "3:50 >", "3:52 -x"])

    def test_a_subtraction_after_two_comparisons_is_one(self) -> None:
        source = "bool f(int a, int b, int c, int d) { return a < b && c > d - 1; }\n"
        self.assertEqual(sites(source), ["1:47 <", "1:51 &&", "1:56 >", "1:60 -"])

    def test_two_comparisons_before_a_parenthesis_are_sites(self) -> None:
        source = "bool f(int a, int b, int c, int d) { return a < b && c > (d + 1); }\n"
        self.assertEqual(sites(source), ["1:47 <", "1:51 &&", "1:56 >", "1:61 +"])

    def test_a_comparison_whose_second_character_reads_as_an_assignment_is_one_site(self) -> None:
        source = "bool f(int rest, int k, int small) {\n  return (rest + k < small || small - rest >= rest + k - small);\n}\n"
        self.assertEqual(sites(source), ["2:16 +", "2:20 <", "2:28 ||", "2:37 -", "2:44 >=", "2:52 +", "2:56 -"])

    def test_each_pair_of_comparisons_in_a_source_is_looked_at(self) -> None:
        self.assertEqual(
            sites(INSIDE + BETWEEN),
            ["1:54 <", "1:60 &&", "1:69 >", "1:71 -x", "2:66 <", "2:74 &&", "2:83 >", "2:85 -x"],
        )

    def test_comparisons_and_tokens_that_the_parser_could_not_place_are_both_looked_at(self) -> None:
        self.assertEqual(sites(SMALLER + INSIDE), ["2:22 <", "5:54 <", "5:60 &&", "5:69 >", "5:71 -x"])
        self.assertEqual(sites(INSIDE + LARGER), ["1:54 <", "1:60 &&", "1:69 >", "1:71 -x", "3:22 >"])

    def test_template_arguments_that_compute_are_left_alone(self) -> None:
        source = "template <int N> int get(int);\nint f(int t) { return get<N + 1>(t) + 1; }\n"
        self.assertEqual(sites(source), ["2:29 +", "2:37 +"])

    def test_template_arguments_with_no_logical_operator_are_left_alone(self) -> None:
        source = "template <typename T> T g(T t);\nint f(int a) { return g<int>(a) + 1; }\n"
        self.assertEqual(sites(source), ["2:33 +"])

    def test_the_arguments_of_a_type_are_left_alone(self) -> None:
        source = (
            "template <bool B> struct S { static const int value = 1; };\n"
            "int f() { return S<true && false>::value + 1; }\n"
        )
        self.assertEqual(sites(source), ["2:25 &&", "2:42 +"])

    def test_a_call_of_a_template_with_a_logical_argument_is_taken_for_two_comparisons(self) -> None:
        # Nothing tells the two apart without the types. The mutants of this reading do not compile, which costs a
        # build each; the mutants of two comparisons taken for template arguments would be missing without a trace.
        source = "template <bool B> int pick();\nint f() { return pick<true && false>() + 1; }\n"
        self.assertEqual(sites(source), ["2:22 <", "2:28 &&", "2:36 >", "2:40 +"])


@unittest.skipUnless(tree_sitter_engine.unavailable() is None, "needs the tree-sitter and tree-sitter-cpp packages")
class BitFieldTest(unittest.TestCase):
    """A constructor after a macro reads as a bit-field, with the base it initializes as the width."""

    def test_the_template_brackets_of_a_base_that_a_constructor_initializes_are_no_sites(self) -> None:
        self.assertEqual(sites(CONSTRUCTOR_AFTER_A_MACRO), [])

    def test_the_width_of_a_bit_field_keeps_its_operator(self) -> None:
        self.assertEqual(sites("struct S { unsigned a : 4 + 4; };\n"), ["1:27 +"])


@unittest.skipUnless(tree_sitter_engine.unavailable() is None, "needs the tree-sitter and tree-sitter-cpp packages")
class DamagedExpressionTest(unittest.TestCase):
    """A class named after a macro reads as a function: its constructors are calls, their parameters expressions."""

    def test_a_reference_parameter_that_reads_as_an_operand_with_an_error_in_it_is_no_site(self) -> None:
        self.assertEqual(sites(CLASS_AFTER_A_MACRO), ["5:38 &"])

    def test_an_operator_with_an_error_in_an_operand_is_a_site_when_the_lexer_reads_it_as_well(self) -> None:
        self.assertEqual(sites("int f(int a, int b) { return (a & b) + g(1 2); }\n"), ["1:33 &", "1:38 +"])
