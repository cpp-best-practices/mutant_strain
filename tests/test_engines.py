import subprocess
import tempfile
import unittest
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

from mutant_strain import NAME, cppcheck_engine, mutators, tree_sitter_engine
from mutant_strain.mutators import Engine, apply_mutant, generate_mutants, operator_sites, resolve_engine
from mutant_strain.operator_sites import EngineError, OperatorSite, Preprocessing

from .tools import OPERATORS_ONLY

# The shared cases are a mixin, so unittest does not run them without an engine; only the type checker sees a TestCase.
if TYPE_CHECKING:
    EngineCasesBase = unittest.TestCase
else:
    EngineCasesBase = object


class EngineCases(EngineCasesBase):
    """Behavior every mutation engine shares; each subclass runs it against one engine."""

    engine: Engine

    def summary(self, source: str) -> list[tuple[int, str, str]]:
        return [
            (mutant.line, mutant.original, mutant.replacement)
            for mutant in generate_mutants("f.cpp", source, engine=self.engine, operators=OPERATORS_ONLY)
        ]

    def test_binary_operators_are_mutated(self) -> None:
        source = "bool f(int a, int b, int c) {\n  return a + b < c && a % b == 0;\n}\n"
        self.assertEqual(
            self.summary(source),
            [(2, "+", "-"), (2, "<", "<="), (2, "<", ">="), (2, "&&", "||"), (2, "%", "*"), (2, "==", "!=")],
        )

    def test_compound_assignments_are_mutated(self) -> None:
        self.assertEqual(self.summary("void f(int a) {\n  a += 1;\n  a /= 2;\n}\n"), [(2, "+=", "-="), (3, "/=", "*=")])

    def test_bitwise_operators_and_shifts_are_mutated(self) -> None:
        source = "unsigned f(unsigned a, unsigned b) {\n  return ((a & b) | (a ^ b)) + (a << 2) + (b >> 1);\n}\n"
        self.assertEqual(
            self.summary(source),
            [
                (2, "&", "|"),
                (2, "|", "&"),
                (2, "^", "&"),
                (2, "+", "-"),
                (2, "<<", ">>"),
                (2, "+", "-"),
                (2, ">>", "<<"),
            ],
        )

    def test_bitwise_and_shift_assignments_are_mutated(self) -> None:
        source = (
            "void f(unsigned a, unsigned b) {\n  a &= b;\n  a |= b;\n  a ^= b;\n  a <<= 2;\n  a >>= 1;\n  a %= b;\n}\n"
        )
        self.assertEqual(
            self.summary(source),
            [(2, "&=", "|="), (3, "|=", "&="), (4, "^=", "&="), (5, "<<=", ">>="), (6, ">>=", "<<="), (7, "%=", "*=")],
        )

    def test_the_address_of_a_value_and_a_reference_are_not_mutated(self) -> None:
        source = (
            "int g(const int& value, int* out);\n"
            "int f(int a) {\n"
            "  int& r = a;\n"
            "  int* p = &a;\n"
            "  return g(r, &a) + *p;\n"
            "}\n"
        )
        self.assertEqual(self.summary(source), [(5, "+", "-")])

    def test_what_is_written_to_a_stream_or_read_from_one_is_not_shifted(self) -> None:
        source = (
            "#include <iostream>\n"
            "void f(int a, int b) {\n"
            '  std::cout << "a: " << a << std::endl;\n'
            "  std::cin >> a >> b;\n"
            "  int c = a << b;\n"
            "}\n"
        )
        self.assertEqual(self.summary(source), [(5, "<<", ">>")])

    def test_a_sum_with_a_string_literal_is_not_mutated(self) -> None:
        source = (
            "#include <string>\n"
            "std::string f(const std::string& name, int a, int b) {\n"
            '  std::string text = "name: " + name;\n'
            '  text += "\\n";\n'
            "  int total = a + b;\n"
            "  return total > 0 ? text : name;\n"
            "}\n"
        )
        self.assertEqual(self.summary(source), [(5, "+", "-"), (6, ">", ">="), (6, ">", "<=")])

    def test_increments_and_decrements_are_mutated(self) -> None:
        source = "int f(int a, int *p) {\n  ++a;\n  a--;\n  return *p++ + --a;\n}\n"
        self.assertEqual(
            self.summary(source),
            [(2, "++", "--"), (3, "--", "++"), (4, "++", "--"), (4, "+", "-"), (4, "--", "++")],
        )

    def test_a_negation_is_mutated(self) -> None:
        source = (
            "int f(int x, bool ok, int *p) {\n  int y = +x;\n  if (!ok) { return -x; }\n  return 2 * -x + *p - ~y;\n}\n"
        )
        self.assertEqual(
            self.summary(source),
            [(3, "!", "!!"), (3, "-", "+"), (4, "*", "/"), (4, "-", "+"), (4, "+", "-"), (4, "-", "+")],
        )

    def test_a_not_before_a_number_is_mutated(self) -> None:
        self.assertEqual(self.summary("bool f() {\n  return !0;\n}\n"), [(2, "!", "!!")])

    def test_the_sign_of_a_number_belongs_to_the_number(self) -> None:
        source = "int g(int, int);\nint f(int x) {\n  return g(x * -1, - 2);\n}\n"
        self.assertEqual(self.summary(source), [(3, "*", "/")])

    def test_template_brackets_are_not_mutated(self) -> None:
        source = (
            "#include <vector>\n"
            "template <typename T> T g(T t) { return t; }\n"
            "void f(double x) {\n"
            "  std::vector<std::pair<int, long>> v;\n"
            "  auto n = static_cast<int>(x);\n"
            "}\n"
        )
        self.assertEqual(self.summary(source), [])

    def test_comments_strings_and_directives_are_not_mutated(self) -> None:
        source = (
            '#define ADD(a, b) ((a) + (b))\n#if VERSION > 1\n#endif\nconst char *f() {\n  return "a < b"; // x - y\n}\n'
        )
        self.assertEqual(self.summary(source), [])

    def test_locations_count_characters(self) -> None:
        source = 'int f(int a, int b) {\n\tauto s = "é"; return a == b;\n}\n'
        mutant = generate_mutants("f.cpp", source, engine=self.engine, operators=OPERATORS_ONLY)[0]
        self.assertEqual((mutant.line, mutant.column, mutant.offset), (2, 25, source.index("==")))
        self.assertEqual(apply_mutant(source, mutant), source.replace("==", "!="))

    def test_line_filter_and_max_per_line(self) -> None:
        source = "int f(int a, int b) {\n  int c = a < b;\n  return a - c;\n}\n"
        mutants = generate_mutants(
            "f.cpp", source, lines={2}, max_per_line=1, engine=self.engine, operators=OPERATORS_ONLY
        )
        self.assertEqual([(mutant.line, mutant.replacement) for mutant in mutants], [(2, "<=")])

    def test_declarators_are_not_mutated(self) -> None:
        source = (
            "using Value = int;\n"
            "struct Foo {};\n"
            "Value *first(Value *values) {\n"
            "  Foo *p = nullptr;\n"
            "  Foo &&r = Foo{};\n"
            "  return values;\n"
            "}\n"
        )
        self.assertEqual(self.summary(source), [])


class LexerEngineTest(EngineCases, unittest.TestCase):
    engine = Engine.LEXER


@unittest.skipUnless(tree_sitter_engine.unavailable() is None, "needs the tree-sitter and tree-sitter-cpp packages")
class TreeSitterEngineTest(EngineCases, unittest.TestCase):
    engine = Engine.TREE_SITTER

    def test_an_operator_in_a_string_is_none_where_the_parser_gave_up(self) -> None:
        # A macro call without a `;` is an error for the parser, which then reads the words of the string as code.
        source = 'PRAGMA(diagnostic error "-Wreturn-stack-address")\nint f(int a, int b) { return a * b; }\n'
        self.assertEqual(self.summary(source), [(2, "*", "/")])

    def test_an_operator_in_a_directive_is_none_where_the_parser_gave_up(self) -> None:
        # A conditional that the source does not close is an error as well, and its condition an expression in it.
        source = "#if !defined(A) || defined(B)\n#ifdef W\nint f(int a, int b) { return a * b; }\n"
        self.assertEqual(self.summary(source), [(3, "*", "/")])


@unittest.skipUnless(cppcheck_engine.unavailable() is None, "needs cppcheck 2.13 or later on PATH")
class CppcheckEngineTest(EngineCases, unittest.TestCase):
    engine = Engine.CPPCHECK

    def test_a_pointer_to_a_type_that_a_header_declares_is_no_product(self) -> None:
        source = (
            '#include "tinyxml2.h"\n'
            "void XMLNode::Swap(StrPair* other, StrPair& second) { (void)other; (void)second; }\n"
            'const char* XMLUtil::writeBoolTrue = "true";\n'
            "int twice(int a) { return a * 2; }\n"
        )
        self.assertEqual(self.summary(source), [(4, "*", "/")])

    def test_an_operator_whose_replacement_the_types_rule_out_is_not_mutated(self) -> None:
        source = (
            "#include <string>\n"
            "#include <vector>\n"
            "std::string join(std::string a, const std::string& b) { a += b; return a + b; }\n"
            "long span(const char* first, const char* last) { return last - first; }\n"
            "long count(const std::vector<int>& v) { return v.end() - v.begin(); }\n"
            "int sum(int a, int b) { a += b; return a - b; }\n"
        )
        self.assertEqual(self.summary(source), [(6, "+=", "-="), (6, "-", "+")])

    def test_operators_in_the_arguments_of_a_macro_of_the_source_are_mutated(self) -> None:
        source = (
            "#include <cstdlib>\n"
            "#define CHECK(condition) do { if (!(condition)) std::abort(); } while (false)\n"
            "#define MAX(a, b) ((a) < (b) ? (b) : (a))\n"
            "int f(int a, int b) {\n"
            "    CHECK(a < b);\n"
            "    return MAX(a + 1,\n"
            "               b - 1);\n"
            "}\n"
        )
        self.assertEqual(
            [(site.line, site.column, site.text) for site in operator_sites(self.engine, source)],
            [(5, 13, "<"), (6, 18, "+"), (7, 18, "-")],
        )

    def test_operators_in_a_branch_of_the_preprocessor_that_cppcheck_does_not_explore_are_mutated(self) -> None:
        source = (
            "#if defined(USE_FAST_PATH) && USE_FAST_PATH > 1\n"
            "int f(int a, int b) { return a + b; }\n"
            "#else\n"
            "int f(int a, int b) { return a - b; }\n"
            "#endif\n"
        )
        self.assertEqual(self.summary(source), [(2, "+", "-"), (4, "-", "+")])

    def test_a_source_cppcheck_cannot_parse_is_an_error(self) -> None:
        source = "int g(int a, int b) { return a * b; }\nint f(int a) { LOG_DEBUG(a) return a + 1; }\n"
        with self.assertRaisesRegex(EngineError, "unknownMacro"):
            generate_mutants("f.cpp", source, engine=self.engine)

    def sites_with_headers(self, source: str, headers: dict[str, str], *definitions: str) -> list[tuple[int, str]]:
        """The sites of `source` when the build gives cppcheck the folder of `headers` and `definitions`."""
        with tempfile.TemporaryDirectory() as directory:
            for name, text in headers.items():
                (Path(directory) / name).write_text(text)
            preprocessing = Preprocessing((Path(directory),), definitions, is_c=False)
            return [(site.line, site.text) for site in operator_sites(self.engine, source, preprocessing)]

    def test_a_macro_that_a_header_of_the_build_defines_is_known(self) -> None:
        source = '#include "log.h"\nint f(int a) { LOG_DEBUG(a) return a + 1; }\n'
        self.assertEqual(self.sites_with_headers(source, {"log.h": "#define LOG_DEBUG(x)\n"}), [(2, "+")])

    def test_a_type_that_a_header_of_the_build_names_rules_out_a_replacement(self) -> None:
        header = "#include <string>\nusing Text = std::string;\n"
        source = (
            '#include "text.h"\nText join(Text a, Text b) { return a + b; }\nint sum(int a, int b) { return a + b; }\n'
        )
        self.assertEqual(self.sites_with_headers(source, {"text.h": header}), [(3, "+")])

    def test_a_test_of_what_the_compiler_supports_says_that_it_does_not(self) -> None:
        header = (
            "#if defined(__has_cpp_attribute) && __has_cpp_attribute(gnu::lifetimebound)\n"
            "#define BOUND [[gnu::lifetimebound]]\n"
            "#elif __has_builtin(__builtin_expect) || __has_feature(cxx_rtti) || __has_include_next(<limits.h>)\n"
            "#define BOUND [[clang::lifetimebound]]\n"
            "#else\n"
            "#define BOUND\n"
            "#endif\n"
        )
        source = '#include "bound.h"\nconst int& first(const int& a BOUND, int b) { return a < b ? a : b; }\n'
        self.assertEqual(self.sites_with_headers(source, {"bound.h": header}, "-DA=1"), [(2, "<")])

    def test_a_header_that_cppcheck_cannot_parse_is_named(self) -> None:
        source = '#include "config.h"\nint sum(int a, int b) { return a + b; }\n'
        with self.assertRaisesRegex(EngineError, r"config\.h:2: #error \"no platform\" \[preprocessorErrorDirective\]"):
            self.sites_with_headers(source, {"config.h": '#ifndef PLATFORM\n#error "no platform"\n#endif\n'}, "-DA=1")


DUMP = """<?xml version="1.0"?>
<dumps language="cpp">
<dump cfg="">
  <rawtokens>
    <file index="0" name="/tmp/source.cpp"/>
    <file index="1" name="/tmp/header.hpp"/>
  </rawtokens>
  <tokenlist>
    <token id="1" file="/tmp/header.hpp" linenr="1" column="10" str="+" astOperand1="9" astOperand2="9"/>
    <token id="2" file="/tmp/source.cpp" linenr="1" column="11" str="*" astOperand1="9" astOperand2="3"/>
    <token id="3" file="/tmp/source.cpp" linenr="1" column="12" str="p"/>
    <token id="4" file="/tmp/source.cpp" linenr="2" column="11" str="-" astOperand1="9"/>
    <token id="5" file="/tmp/source.cpp" linenr="2" column="14" str="+" macroName="ADD" astOperand1="9" astOperand2="9"/>
    <token id="6" file="/tmp/source.cpp" linenr="2" column="23" str="&lt;" astOperand1="9" astOperand2="9"/>
    <token id="7" file="/tmp/source.cpp" linenr="2" column="10" str="+" astOperand1="9" astOperand2="9"/>
  </tokenlist>
  <scopes>
    <scope id="8">
      <varlist>
        <var id="10"/>
      </varlist>
    </scope>
  </scopes>
  <variables>
    <var id="10" nameToken="3" typeStartToken="9" typeEndToken="2"/>
  </variables>
</dump>
<dump cfg="X">
  <rawtokens>
    <file index="0" name="/tmp/source.cpp"/>
  </rawtokens>
  <tokenlist>
    <token id="11" fileIndex="0" linenr="2" column="23" str="&lt;" astOperand1="9" astOperand2="9"/>
    <token id="12" fileIndex="0" linenr="3" column="3" str="==" astOperand1="9" astOperand2="9"/>
  </tokenlist>
</dump>
</dumps>
"""
# The lexer reads a product in the first line: only what cppcheck says of `p`, that it is declared there, rules it out.
DUMP_SOURCE = "y = r(Foo *p);\nint x = a+-b + ADD(a) < c;\nb == c;\n"
# The `-` of `-b`, which has one operand in the dump.
SIGN = OperatorSite("-", 2, 11, DUMP_SOURCE.index("-"), negates=True)


class CppcheckDumpTest(unittest.TestCase):
    def test_the_operators_of_the_main_file_without_declarators_or_macros(self) -> None:
        self.assertEqual(
            cppcheck_engine.sites_from_dump(DUMP, DUMP_SOURCE),
            [
                OperatorSite("+", 2, 10, DUMP_SOURCE.index("+")),
                SIGN,
                OperatorSite("<", 2, 23, DUMP_SOURCE.index("<")),
                OperatorSite("==", 3, 3, DUMP_SOURCE.index("==")),
            ],
        )

    def test_an_increment_or_a_decrement_is_a_site_with_its_one_operand(self) -> None:
        dump = one_configuration(
            'id="1" column="2" str="++" astOperand1="8"', 'id="2" column="6" str="--" astOperand1="9"'
        )
        self.assertEqual(
            cppcheck_engine.sites_from_dump(dump, "a++; --b;"),
            [OperatorSite("++", 1, 2, 1), OperatorSite("--", 1, 6, 5)],
        )

    def test_a_negation_is_a_site_with_its_one_operand(self) -> None:
        dump = one_configuration(
            'id="1" column="1" str="!" astOperand1="8"',
            'id="2" column="6" str="-" astOperand1="9"',
            'id="9" column="7" str="b" type="name"',
        )
        self.assertEqual(
            cppcheck_engine.sites_from_dump(dump, "!a + -b;"),
            [OperatorSite("!", 1, 1, 0, negates=True), OperatorSite("-", 1, 6, 5, negates=True)],
        )

    def test_a_negation_has_one_operand_and_is_not_from_a_macro(self) -> None:
        for text, attributes in (
            ("!", ""),
            ("!", 'astOperand2="9"'),
            ("!", 'astOperand1="8" astOperand2="9"'),
            ("!", 'astOperand1="8" macroName="NOT"'),
            ("~", 'astOperand1="8"'),
        ):
            with self.subTest(text=text, attributes=attributes):
                dump = one_configuration(f'id="1" column="1" str="{text}" {attributes}')
                self.assertEqual(cppcheck_engine.sites_from_dump(dump, f"{text}a;"), [])

    def test_the_sign_of_a_number_after_a_cast_is_no_site(self) -> None:
        number, name = 'id="2" column="16" str="1" type="number"', 'id="2" column="16" str="b" type="name"'
        sign = 'id="1" column="15" str="-" astOperand1="2"'
        self.assertEqual(cppcheck_engine.sites_from_dump(one_configuration(sign, number), "a = (unsigned)-1;"), [])
        self.assertEqual(
            cppcheck_engine.sites_from_dump(one_configuration(sign, name), "a = (unsigned)-b;"),
            [OperatorSite("-", 1, 15, 14, negates=True)],
        )

    def test_an_increment_without_an_operand_is_no_site(self) -> None:
        dump = one_configuration('id="1" column="2" str="++"', 'id="2" column="6" str="--" astOperand2="9"')
        self.assertEqual(cppcheck_engine.sites_from_dump(dump, "a++; --b;"), [])

    def test_an_operator_that_nothing_replaces_is_no_site(self) -> None:
        dump = one_configuration('id="1" column="3" str="=" astOperand1="8" astOperand2="9"')
        self.assertEqual(cppcheck_engine.sites_from_dump(dump, "a = b;"), [])

    def test_a_token_without_a_place_is_dropped(self) -> None:
        # The name is on the line, so the lexer is not asked about what cppcheck has nothing of.
        name, operator = 'id="2" column="1" str="a"', 'id="1" str="+" astOperand1="8" astOperand2="9"'
        without_a_line = one_configuration(name, f'column="3" {operator}').replace(f'{LINE_1}column="3"', 'column="3"')
        for dump in (one_configuration(name, operator), without_a_line):
            with self.subTest(dump=dump):
                self.assertEqual(cppcheck_engine.sites_from_dump(dump, "a + b;"), [])

    def test_a_dump_that_cannot_be_read_is_an_error(self) -> None:
        with self.assertRaisesRegex(EngineError, "^cannot read the cppcheck dump: unclosed token: line 1, column 0$"):
            cppcheck_engine.sites_from_dump("<dumps", "a + b;")

    def test_tokens_that_do_not_match_the_source_are_dropped(self) -> None:
        self.assertEqual(
            cppcheck_engine.sites_from_dump(DUMP, DUMP_SOURCE.replace("==", "!=")),
            [OperatorSite("+", 2, 10, DUMP_SOURCE.index("+")), SIGN, OperatorSite("<", 2, 23, DUMP_SOURCE.index("<"))],
        )


LINE_1 = 'linenr="1" '


def one_configuration(*tokens: str) -> str:
    """The dump of a source that has one configuration, from the attributes of each of its tokens.

    A token is on the first line unless it names another one, and has a number of its own unless it names one.
    """
    lines = "".join(
        f'    <token fileIndex="0" {"" if "linenr=" in token else LINE_1}{"" if "id=" in token else f"""id="t{number}" """}'
        f"{token}/>\n"
        for number, token in enumerate(tokens)
    )
    return f'<dumps>\n<dump cfg="">\n  <tokenlist>\n{lines}  </tokenlist>\n</dump>\n</dumps>\n'


CHAR_POINTER = 'valueType-type="char" valueType-pointer="1"'
DIFFERENCE = 'valueType-type="int" valueType-originalTypeName="ptrdiff_t"'
CONTAINER = 'valueType-type="container"'
ITERATOR = 'valueType-type="iterator"'
INT = 'valueType-type="int"'


class CppcheckTypesTest(unittest.TestCase):
    """The types in the dump rule out the operators whose replacement cannot compile."""

    def sites(self, source: str, left: str, operator: str, right: str) -> list[str]:
        """The sites of `left operator right`, each side and the operator given with the types cppcheck found."""
        text, _, own = operator.partition(" ")
        column = source.index(f" {text} ") + 2
        dump = one_configuration(
            f'id="1" column="1" str="a" {left}',
            f'id="2" column="{column}" str="{escape(text)}" astOperand1="1" astOperand2="3" {own}',
            f'id="3" column="{column + len(text) + 1}" str="b" {right}',
        )
        return [site.text for site in cppcheck_engine.sites_from_dump(dump, source)]

    def test_the_difference_of_two_pointers_is_no_site_because_their_sum_does_not_compile(self) -> None:
        self.assertEqual(self.sites("a - b;", CHAR_POINTER, f"- {DIFFERENCE}", CHAR_POINTER), [])

    def test_the_difference_of_two_pointers_to_a_type_that_no_header_was_read_for_is_no_site(self) -> None:
        self.assertEqual(self.sites("a - b;", "", f"- {DIFFERENCE}", ""), [])

    def test_a_difference_that_has_its_type_from_an_operand_is_a_site(self) -> None:
        for left, right in ((DIFFERENCE, INT), (INT, DIFFERENCE), (INT, 'valueType-originalTypeName="std::ptrdiff_t"')):
            with self.subTest(left=left, right=right):
                self.assertEqual(self.sites("a - b;", left, f"- {DIFFERENCE}", right), ["-"])

    def test_a_sum_that_is_a_ptrdiff_t_is_a_site(self) -> None:
        self.assertEqual(self.sites("a + b;", "", f"+ {DIFFERENCE}", ""), ["+"])

    def test_the_difference_of_two_iterators_is_no_site(self) -> None:
        self.assertEqual(self.sites("a - b;", ITERATOR, "-", ITERATOR), [])

    def test_an_iterator_that_is_moved_by_a_number_is_a_site(self) -> None:
        self.assertEqual(self.sites("a - b;", ITERATOR, f"- {ITERATOR}", INT), ["-"])
        self.assertEqual(self.sites("a + b;", ITERATOR, f"+ {ITERATOR}", ITERATOR), ["+"])

    def test_arithmetic_with_a_container_is_no_site_because_a_string_has_no_difference(self) -> None:
        for source, left, right in (
            ("a + b;", CONTAINER, CONTAINER),
            ("a + b;", CHAR_POINTER, CONTAINER),
            ("a += b;", CONTAINER, 'valueType-type="char"'),
        ):
            with self.subTest(source=source, left=left):
                operator = source.split()[1]
                self.assertEqual(self.sites(source, left, f"{operator} {CONTAINER}", right), [])

    def test_a_comparison_of_containers_is_a_site(self) -> None:
        self.assertEqual(self.sites("a == b;", CONTAINER, '== valueType-type="bool"', CONTAINER), ["=="])
        self.assertEqual(self.sites("a < b;", CONTAINER, '< valueType-type="bool"', CONTAINER), ["<"])

    def test_the_operators_after_one_that_the_types_rule_out_are_read(self) -> None:
        dump = one_configuration(
            f'id="1" column="3" str="-" astOperand1="8" astOperand2="9" {DIFFERENCE}',
            'id="2" column="10" str="+" astOperand1="8" astOperand2="9"',
        )
        self.assertEqual([site.text for site in cppcheck_engine.sites_from_dump(dump, "a - b; c + d;")], ["+"])

    def test_an_operand_that_the_dump_does_not_hold_says_nothing(self) -> None:
        for own, sites in (("", ["-"]), (DIFFERENCE, []), (CONTAINER, ["-"])):
            with self.subTest(own=own):
                dump = one_configuration(f'id="2" column="3" str="-" astOperand1="8" astOperand2="9" {own}')
                self.assertEqual([site.text for site in cppcheck_engine.sites_from_dump(dump, "a - b;")], sites)


class CppcheckDeclaratorTest(unittest.TestCase):
    """cppcheck reads a source without its headers, so a pointer to a type of theirs is a product for it."""

    def test_a_declarator_by_where_it_stands_is_no_site(self) -> None:
        source = "void swap(StrPair* other, StrPair& second, StrPair&& third) { use(other * 2, flag & 1, a && b); }"
        operators = [
            f'id="{index}" column="{column + 1}" str="{escape(source[column : column + length])}" '
            'astOperand1="98" astOperand2="99"'
            for index, (column, length) in enumerate([(17, 1), (33, 1), (50, 2), (72, 1), (82, 1), (89, 2)])
        ]
        sites = cppcheck_engine.sites_from_dump(one_configuration(*operators), source)
        self.assertEqual([f"{site.column} {site.text}" for site in sites], ["73 *", "83 &", "90 &&"])


def operator(text: str, column: int, more: str = "") -> str:
    """A binary operator of a dump, at `column` of the first line unless `more` names another line."""
    return f'column="{column}" str="{escape(text)}" astOperand1="98" astOperand2="99" {more}'


def negation(text: str, column: int) -> str:
    """A `!` or `-` of a dump before its one operand, at `column` of the first line."""
    return f'column="{column}" str="{text}" astOperand1="98"'


def placed(sites: list[OperatorSite]) -> list[str]:
    return [f"{site.line}:{site.column} {site.text}" for site in sites]


class CppcheckMacroArgumentTest(unittest.TestCase):
    """cppcheck gives what a macro expands to the position of its call, the arguments that the user wrote too."""

    def sites(self, source: str, *tokens: str) -> list[str]:
        return placed(cppcheck_engine.sites_from_dump(one_configuration(*tokens), source))

    def test_an_operator_at_the_position_of_a_call_is_where_the_lexer_reads_it_in_the_arguments(self) -> None:
        self.assertEqual(self.sites("x = 1; CHECK(a < b);", operator("<", 8)), ["1:16 <"])

    def test_the_arguments_can_go_on_over_several_lines(self) -> None:
        source = "c = MAX(a + 1,\n        b - 1);"
        self.assertEqual(self.sites(source, operator("+", 5), operator("-", 5)), ["1:11 +", "2:11 -"])

    def test_the_column_of_the_call_is_counted_in_bytes(self) -> None:
        self.assertEqual(self.sites('s = "é"; CHECK(a < b);', operator("<", 11)), ["1:18 <"])

    def test_only_the_operators_that_cppcheck_read_in_the_call_are_sites(self) -> None:
        # A macro may leave an argument out of what it expands to: its operators are not compiled.
        self.assertEqual(self.sites("TRACE(a < b, c + d);", operator("+", 1)), ["1:16 +"])

    def test_an_operator_that_the_macro_wrote_is_not_one_of_its_arguments(self) -> None:
        self.assertEqual(
            self.sites("MAX(a < b, c + d);", operator("<", 1, 'macroName="MAX"'), operator("+", 1)), ["1:14 +"]
        )

    def test_a_negation_at_the_position_of_a_call_is_where_the_lexer_reads_one_in_the_arguments(self) -> None:
        # cppcheck read no subtraction in the call: the `-` between `b` and `c` is none of its operators.
        self.assertEqual(self.sites("CHECK(!a, -b - c);", negation("!", 1), negation("-", 1)), ["1:7 !", "1:11 -"])

    def test_a_subtraction_at_the_position_of_a_call_is_no_negation_in_the_arguments(self) -> None:
        self.assertEqual(self.sites("CHECK(-b - c);", operator("-", 1)), ["1:10 -"])

    def test_an_operator_whose_replacement_the_types_rule_out_is_no_site_in_an_argument_either(self) -> None:
        self.assertEqual(self.sites("CHECK(last - first);", operator("-", 1, DIFFERENCE)), [])

    def test_an_operator_outside_the_parentheses_of_the_call_is_not_an_argument(self) -> None:
        source = "a < b; CHECK(c < d) < e;"
        self.assertEqual(self.sites(source, operator("<", 8)), ["1:16 <"])

    def test_parentheses_inside_the_arguments_do_not_end_them(self) -> None:
        self.assertEqual(self.sites("CHECK((a < b), f(c < d));", operator("<", 1)), ["1:10 <", "1:20 <"])

    def test_each_call_has_the_operators_that_cppcheck_read_in_it(self) -> None:
        source = "CHECK(a < b);\nCHECK(c + d < e);"
        self.assertEqual(self.sites(source, operator("<", 1), operator("+", 1, 'linenr="2"')), ["1:9 <", "2:9 +"])

    def test_a_name_without_arguments_has_no_operator_of_its_own(self) -> None:
        # `or` is `||` for cppcheck, at the place of the word.
        self.assertEqual(self.sites("a or b; (c || d);", operator("||", 3)), [])

    def test_a_place_that_is_no_call_does_not_end_the_search_for_the_calls(self) -> None:
        self.assertEqual(self.sites("a or b; CHECK(c < d);", operator("||", 3), operator("<", 9)), ["1:17 <"])

    def test_arguments_that_the_source_ends_in_have_none(self) -> None:
        self.assertEqual(self.sites("CHECK(a < b;", operator("<", 1)), [])

    def test_a_position_where_no_token_starts_is_no_call(self) -> None:
        for column in (2, 0, 40):
            with self.subTest(column=column):
                self.assertEqual(self.sites("CHECK(a < b);", operator("<", column)), [])

    def test_a_column_before_the_first_one_is_no_call(self) -> None:
        # cppcheck gives a token that it adds itself the column 0, which is not the end of the line.
        self.assertEqual(self.sites("x = F\n(a < b);", operator("<", 0)), [])

    def test_a_line_that_the_source_does_not_have_is_no_call(self) -> None:
        self.assertEqual(self.sites("CHECK(a < b);", operator("<", 1, 'linenr="7"'), 'column="1" str="CHECK"'), [])

    def test_a_site_that_cppcheck_places_itself_is_there_once(self) -> None:
        # A call of a macro that a header defines is a function call for cppcheck.
        self.assertEqual(self.sites("CHECK(a < b);", operator("<", 9), operator("<", 1)), ["1:9 <"])


BRANCHES = (
    "#if defined(USE_FAST_PATH) && USE_FAST_PATH > 1\n"
    "int f(int a, int b) { return a + b; }\n"
    "#else\n"
    "int f(int a, int b) { return a - b; }\n"
    "#endif\n"
)


class CppcheckUnexploredBranchTest(unittest.TestCase):
    """cppcheck is given no definitions, so the dump lacks the branches that depend on the value of a macro."""

    def sites(self, source: str, *tokens: str) -> list[str]:
        return placed(cppcheck_engine.sites_from_dump(one_configuration(*tokens), source))

    def test_a_branch_that_the_dump_has_no_token_of_has_the_sites_of_the_lexer(self) -> None:
        self.assertEqual(self.sites(BRANCHES, operator("-", 32, 'linenr="4"')), ["2:32 +", "4:32 -"])

    def test_a_branch_that_the_dump_has_a_token_of_has_the_sites_of_cppcheck_alone(self) -> None:
        # The types of cppcheck rule this difference out, and the lexer does not bring it back.
        tokens = ['linenr="2" column="1" str="int"', operator("-", 32, f'linenr="4" {DIFFERENCE}')]
        self.assertEqual(self.sites(BRANCHES, *tokens), [])

    def test_the_token_of_another_file_on_the_same_line_does_not_explore_a_branch(self) -> None:
        tokens = ['linenr="2" column="1" str="int"', operator("-", 32, 'linenr="4"')]
        dump = one_configuration(*tokens).replace('fileIndex="0" id="t0"', 'fileIndex="1" id="t0"')
        self.assertEqual(placed(cppcheck_engine.sites_from_dump(dump, BRANCHES)), ["2:32 +", "4:32 -"])

    def test_the_raw_tokens_that_an_older_cppcheck_lists_in_a_configuration_explore_nothing(self) -> None:
        # They are the tokens of every branch, from before the preprocessor chose.
        raw = '  <rawtokens>\n    <tok fileIndex="0" linenr="2" column="1" str="int"/>\n  </rawtokens>\n  <tokenlist>'
        dump = one_configuration(operator("-", 32, 'linenr="4"')).replace("  <tokenlist>", raw)
        self.assertEqual(placed(cppcheck_engine.sites_from_dump(dump, BRANCHES)), ["2:32 +", "4:32 -"])

    def test_a_branch_inside_a_branch_is_one_of_its_own(self) -> None:
        source = "#ifdef A\na + b;\n#ifdef B\nc - d;\n#endif\ne * f;\n#endif\ng / h;\n"
        tokens = [operator("+", 3, 'linenr="2"'), 'linenr="6" column="1" str="e"', 'linenr="8" column="1" str="g"']
        self.assertEqual(self.sites(source, *tokens), ["2:3 +", "4:3 -"])

    def test_the_code_before_the_first_branch_and_after_the_last_one_is_read_like_a_branch(self) -> None:
        source = "a + b;\n#ifdef A\nc - d;\n#endif\ne / f;\n"
        self.assertEqual(self.sites(source, 'linenr="3" column="1" str="c"'), ["1:3 +", "5:3 /"])

    def test_the_first_token_of_a_source_is_of_its_first_part(self) -> None:
        source = "a\n+ b;\n#ifdef A\nc - d;\n#endif\n"
        self.assertEqual(self.sites(source, 'column="1" str="a"'), ["4:3 -"])

    def test_a_branch_is_explored_when_one_configuration_has_a_token_of_it(self) -> None:
        first = one_configuration('linenr="2" column="1" str="int"')
        second = one_configuration('linenr="4" column="1" str="int"')
        dump = first.replace("</dumps>\n", second.partition("<dumps>\n")[2])
        self.assertEqual(placed(cppcheck_engine.sites_from_dump(dump, BRANCHES)), [])


SCRATCH_SOURCE = "/scratch/mutant_strain-cppcheck-x/source.cpp"
CPPCHECK_STDERR = (
    f"{SCRATCH_SOURCE}\t3\tmismatchingContainerExpression\tIterators to containers from different expressions are "
    "used together.\n"
    f"{SCRATCH_SOURCE}\t528\tsyntaxError\tsyntax error\n"
    f"{SCRATCH_SOURCE}\t12\tunknownMacro\tThere is an unknown macro here somewhere. If LOG is a macro then please "
    "configure it.\n"
)


class CppcheckParseFailureTest(unittest.TestCase):
    def test_parse_failures_are_reported(self) -> None:
        self.assertEqual(
            cppcheck_engine.parse_failures(CPPCHECK_STDERR, SCRATCH_SOURCE),
            [
                "line 528: syntax error [syntaxError]",
                "line 12: There is an unknown macro here somewhere. If LOG is a macro then please configure it. "
                "[unknownMacro]",
            ],
        )

    def test_an_error_directive_that_stops_the_only_configuration_is_a_failure(self) -> None:
        # cppcheck 2.19 says this only when the file reaches `#error` read alone; a configuration that reaches one
        # among others is left out without a word.
        stderr = f'{SCRATCH_SOURCE}\t3\tpreprocessorErrorDirective\t#error "headers of different versions are mixed"\n'
        self.assertEqual(
            cppcheck_engine.parse_failures(stderr, SCRATCH_SOURCE),
            ['line 3: #error "headers of different versions are mixed" [preprocessorErrorDirective]'],
        )

    def test_a_dump_without_a_configuration_is_a_source_without_code(self) -> None:
        # What cppcheck 2.19 writes for an empty file, comments alone or a lone include guard: not a failure.
        dump = '<?xml version="1.0"?>\n<dumps language="cpp">\n<rawtokens/>\n</dumps>\n'
        self.assertEqual(cppcheck_engine.sites_from_dump(dump, "// nothing to mutate\n"), [])

    def test_a_failure_in_a_header_names_the_header(self) -> None:
        stderr = "/s/my include/json/config.h\t78\tsyntaxError\tfailed to evaluate #if condition\n"
        self.assertEqual(
            cppcheck_engine.parse_failures(stderr, SCRATCH_SOURCE),
            ["/s/my include/json/config.h:78: failed to evaluate #if condition [syntaxError]"],
        )

    def test_a_message_that_quotes_a_tab_keeps_it(self) -> None:
        stderr = f"{SCRATCH_SOURCE}\t4\tsyntaxError\tsyntax error: '\tA'\n"
        self.assertEqual(
            cppcheck_engine.parse_failures(stderr, SCRATCH_SOURCE), ["line 4: syntax error: '\tA' [syntaxError]"]
        )

    def test_findings_alone_are_not_failures(self) -> None:
        first = CPPCHECK_STDERR.splitlines(keepends=True)[0]
        self.assertEqual(cppcheck_engine.parse_failures(first, SCRATCH_SOURCE), [])


TEMPLATE = "--template={file}\t{line}\t{id}\t{message}"


class CppcheckRunTest(unittest.TestCase):
    """How cppcheck is run and what is made of its answer, with a stand-in for the program."""

    def run_dump(
        self,
        dump: bytes | None,
        stderr: str = "",
        exit_code: int = 0,
        source: str = "int a;\n",
        preprocessing: Preprocessing | None = None,
    ) -> str:
        """What `run_dump` returns when cppcheck writes `dump` (None: nothing) beside the source and says `stderr`,
        where it names the source `SCRATCH_SOURCE`."""

        def stand_in(command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
            self.command, self.options = command, options
            self.path = Path(command[-1])
            self.written = self.path.read_bytes()
            if dump is not None:
                self.path.with_name(self.path.name + ".dump").write_bytes(dump)
            return subprocess.CompletedProcess(command, exit_code, "", stderr.replace(SCRATCH_SOURCE, str(self.path)))

        with mock.patch("mutant_strain.cppcheck_engine.subprocess.run", side_effect=stand_in):
            return cppcheck_engine.run_dump(source, preprocessing)

    def test_the_source_is_analysed_alone_in_a_scratch_folder_that_is_removed(self) -> None:
        self.assertEqual(self.run_dump(b"<dumps/>"), "<dumps/>")
        self.assertEqual(self.path.name, "source.cpp")
        self.assertTrue(self.path.parent.name.startswith(f"{NAME}-cppcheck-"), self.path)
        self.assertFalse(self.path.parent.exists())
        self.assertEqual(
            self.command,
            ["cppcheck", "--dump", "--quiet", "--language=c++", TEMPLATE, str(self.path)],
        )
        self.assertEqual(self.options, {"capture_output": True, "text": True, "check": False})

    def test_a_cxx_unit_of_the_build_is_read_as_cxx(self) -> None:
        self.run_dump(b"<dumps/>", preprocessing=Preprocessing((Path("/s/src"),), (), is_c=False))
        self.assertIn("--language=c++", self.command)

    def test_the_sites_come_from_the_dump_of_the_source_as_the_build_reads_it(self) -> None:
        preprocessing = Preprocessing((Path("/s/src"),), ("-DA=1",), is_c=False)
        with mock.patch.object(cppcheck_engine, "run_dump", return_value=DUMP) as run_dump:
            sites = cppcheck_engine.operator_sites(DUMP_SOURCE, preprocessing)
        run_dump.assert_called_once_with(DUMP_SOURCE, preprocessing)
        self.assertEqual(sites, cppcheck_engine.sites_from_dump(DUMP, DUMP_SOURCE))
        self.assertNotEqual(sites, [])

    def test_the_build_gives_cppcheck_its_folders_of_headers_its_macros_and_its_language(self) -> None:
        preprocessing = Preprocessing((Path("/s/src"), Path("/s/include")), ("-DA=1", "-DB="), is_c=True)
        self.run_dump(b"<dumps/>", preprocessing=preprocessing)
        self.assertEqual(
            self.command,
            [
                "cppcheck",
                "--dump",
                "--quiet",
                "--language=c",
                TEMPLATE,
                "-I/s/src",
                "-I/s/include",
                "-DA=1",
                "-DB=",
                *cppcheck_engine.FEATURE_TESTS,
                str(self.path),
            ],
        )

    def test_bytes_that_are_not_text_reach_cppcheck_and_come_back_as_they_were(self) -> None:
        # A source in another encoding is read with its odd bytes kept, and must be written and read the same way.
        source = b"int a; // caf\xe9\n".decode("utf-8", "surrogateescape")
        self.assertEqual(self.run_dump(b"<dumps>caf\xe9</dumps>", source=source), "<dumps>caf\udce9</dumps>")
        self.assertEqual(self.written, b"int a; // caf\xe9\n")

    def test_a_cppcheck_that_cannot_be_started_is_an_error_of_the_engine(self) -> None:
        with mock.patch("mutant_strain.cppcheck_engine.subprocess.run", side_effect=OSError("no such file")):
            with self.assertRaises(EngineError) as raised:
                cppcheck_engine.run_dump("int a;\n")
        self.assertEqual(str(raised.exception), "the cppcheck engine needs cppcheck on PATH: no such file")

    def test_no_dump_is_an_error_with_the_exit_code_and_what_cppcheck_said(self) -> None:
        with self.assertRaises(EngineError) as raised:
            self.run_dump(None, stderr="  cannot open the file\n", exit_code=2)
        self.assertEqual(str(raised.exception), "cppcheck wrote no dump (exit code 2): cannot open the file")

    def test_a_configuration_that_cppcheck_gave_up_on_is_an_error_with_its_first_reason(self) -> None:
        with self.assertRaises(EngineError) as raised:
            self.run_dump(b"<dumps/>", stderr=CPPCHECK_STDERR)
        self.assertEqual(str(raised.exception), "cppcheck cannot parse it, line 528: syntax error [syntaxError]")

    def test_findings_that_are_not_parse_failures_leave_the_dump_usable(self) -> None:
        self.assertEqual(self.run_dump(b"<dumps/>", stderr=CPPCHECK_STDERR.splitlines(keepends=True)[0]), "<dumps/>")


class CppcheckVersionTest(unittest.TestCase):
    """Whether the engine can use the cppcheck on PATH: older versions than 2.13 lose mutants without a word (#143)."""

    def unavailable(self, version: str | None) -> str | None:
        """What the engine says of a cppcheck whose `--version` prints `version`, or of none when it is None."""
        printed = subprocess.CompletedProcess([], 0, f"{version}\n", "")
        missing = OSError("no such file") if version is None else None
        with mock.patch(
            "mutant_strain.cppcheck_engine.subprocess.run", return_value=printed, side_effect=missing
        ) as run:
            problem = cppcheck_engine.unavailable()
        run.assert_called_once_with(["cppcheck", "--version"], capture_output=True, text=True, check=False)
        return problem

    def test_cppcheck_2_13_and_later_are_supported(self) -> None:
        for version in ("Cppcheck 2.13.0", "Cppcheck 2.20.0", "Cppcheck 2.23.0", "Cppcheck 2.24 dev", "Cppcheck 3.0"):
            with self.subTest(version=version):
                self.assertIsNone(self.unavailable(version))

    def test_an_older_cppcheck_is_refused_with_what_it_says_it_is(self) -> None:
        for version in ("Cppcheck 2.12.1", "Cppcheck 2.9", "Cppcheck 1.90"):
            with self.subTest(version=version):
                self.assertEqual(
                    self.unavailable(version),
                    f'the cppcheck engine needs cppcheck 2.13 or later: `cppcheck --version` says "{version}"',
                )

    def test_a_version_that_cannot_be_read_is_refused(self) -> None:
        for version in ("Cppcheck Premium 25.6.0", ""):
            with self.subTest(version=version):
                self.assertEqual(
                    self.unavailable(version),
                    f'the cppcheck engine needs cppcheck 2.13 or later: `cppcheck --version` says "{version}"',
                )

    def test_no_cppcheck_on_path_is_missing(self) -> None:
        self.assertEqual(self.unavailable(None), "the cppcheck engine needs cppcheck on PATH")


class TreeSitterAvailabilityTest(unittest.TestCase):
    def test_the_engine_needs_both_packages(self) -> None:
        for missing in ("tree_sitter", "tree_sitter_cpp"):
            with self.subTest(missing=missing):
                with mock.patch(
                    "mutant_strain.tree_sitter_engine.importlib.util.find_spec",
                    side_effect=lambda name, missing=missing: None if name == missing else mock.sentinel.spec,
                ):
                    self.assertEqual(tree_sitter_engine.unavailable(), tree_sitter_engine.MISSING)
        with mock.patch(
            "mutant_strain.tree_sitter_engine.importlib.util.find_spec", return_value=mock.sentinel.spec
        ) as find_spec:
            self.assertIsNone(tree_sitter_engine.unavailable())
        self.assertEqual([call.args[0] for call in find_spec.call_args_list], ["tree_sitter", "tree_sitter_cpp"])


class ResolveEngineTest(unittest.TestCase):
    def available(self, cppcheck: bool, tree_sitter: bool) -> None:
        for module, available in ((cppcheck_engine, cppcheck), (tree_sitter_engine, tree_sitter)):
            patcher = mock.patch.object(module, "unavailable", return_value=None if available else module.MISSING)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_auto_prefers_tree_sitter(self) -> None:
        for cppcheck in (True, False):
            with self.subTest(cppcheck=cppcheck):
                self.available(cppcheck=cppcheck, tree_sitter=True)
                self.assertIs(resolve_engine(Engine.AUTO), Engine.TREE_SITTER)

    def test_auto_takes_the_lexer_without_tree_sitter_and_never_cppcheck(self) -> None:
        # cppcheck is the engine of those who ask for it (#67): it reads every header that a file includes, and it
        # stops a run at a file that it cannot parse, so being installed does not make it the choice.
        for cppcheck in (True, False):
            with self.subTest(cppcheck=cppcheck):
                self.available(cppcheck=cppcheck, tree_sitter=False)
                self.assertIs(resolve_engine(Engine.AUTO), Engine.LEXER)

    def test_cppcheck_is_the_engine_when_it_is_asked_for(self) -> None:
        self.available(cppcheck=True, tree_sitter=True)
        self.assertIs(resolve_engine(Engine.CPPCHECK), Engine.CPPCHECK)

    def test_requested_engine_must_be_available(self) -> None:
        self.available(cppcheck=False, tree_sitter=False)
        for engine, missing in (
            (Engine.CPPCHECK, cppcheck_engine.MISSING),
            (Engine.TREE_SITTER, tree_sitter_engine.MISSING),
        ):
            with self.subTest(engine=engine), self.assertRaises(EngineError) as refused:
                resolve_engine(engine)
            self.assertEqual(str(refused.exception), missing)
        self.assertIs(resolve_engine(Engine.LEXER), Engine.LEXER)

    def test_a_requested_engine_that_cannot_run_is_refused_with_why(self) -> None:
        old = 'the cppcheck engine needs cppcheck 2.13 or later: `cppcheck --version` says "Cppcheck 2.9"'
        with (
            mock.patch.object(cppcheck_engine, "unavailable", return_value=old),
            self.assertRaises(EngineError) as refused,
        ):
            resolve_engine(Engine.CPPCHECK)
        self.assertEqual(str(refused.exception), old)

    def parser(self, *sites: OperatorSite) -> mock.Mock:
        """An engine that parses, can run, and finds `sites`."""
        parser = mock.Mock()
        parser.unavailable.return_value = None
        parser.operator_sites.return_value = list(sites)
        return parser

    def test_the_engine_that_parses_is_given_the_source_and_how_the_build_reads_it(self) -> None:
        preprocessing = Preprocessing((Path("/s"),), ("-DA=1",), is_c=False)
        for engine in (Engine.CPPCHECK, Engine.TREE_SITTER):
            parser = self.parser(OperatorSite("<", 1, 3, 2))
            with self.subTest(engine=engine), mock.patch.dict(mutators.PARSING_ENGINES, {engine: parser}):
                self.assertEqual(operator_sites(engine, "a < b", preprocessing), [OperatorSite("<", 1, 3, 2)])
                self.assertEqual(operator_sites(engine, "a < b"), [OperatorSite("<", 1, 3, 2)])
                self.assertEqual(
                    parser.operator_sites.call_args_list, [mock.call("a < b", preprocessing), mock.call("a < b", None)]
                )

    def test_what_an_engine_that_parses_takes_for_a_shift_is_left_out_when_it_writes_to_a_stream(self) -> None:
        parser = self.parser(OperatorSite("<<", 1, 5, 4), OperatorSite("+", 1, 10, 9))
        with mock.patch.dict(mutators.PARSING_ENGINES, {Engine.TREE_SITTER: parser}):
            self.assertEqual(operator_sites(Engine.TREE_SITTER, "out << a + b;"), [OperatorSite("+", 1, 10, 9)])

    def test_what_an_engine_that_parses_takes_for_a_sum_is_left_out_when_an_operand_is_a_string_literal(self) -> None:
        parser = self.parser(OperatorSite("+", 1, 10, 9), OperatorSite("+", 1, 21, 20))
        with mock.patch.dict(mutators.PARSING_ENGINES, {Engine.TREE_SITTER: parser}):
            sites = operator_sites(Engine.TREE_SITTER, 's = "a " + b; t = c + d;')
        self.assertEqual(sites, [OperatorSite("+", 1, 21, 20)])

    def test_a_site_is_a_token_of_the_compiled_code_with_the_text_of_the_site(self) -> None:
        source = 'ADD("a + b", c + d) /* e + f */ <= g;'
        in_a_string, in_the_code, in_a_comment = (OperatorSite("+", 1, column, column - 1) for column in (8, 16, 26))
        half_an_operator = OperatorSite("<", 1, 33, 32)
        parser = self.parser(in_a_string, in_the_code, in_a_comment, half_an_operator)
        with mock.patch.dict(mutators.PARSING_ENGINES, {Engine.CPPCHECK: parser}):
            self.assertEqual(operator_sites(Engine.CPPCHECK, source), [in_the_code])


if __name__ == "__main__":
    unittest.main()
