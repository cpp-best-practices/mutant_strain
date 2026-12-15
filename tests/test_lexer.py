import unittest
from unittest import mock

from mutant_strain import lexer
from mutant_strain.lexer import TokenKind, branch_points, compiled, is_identifier, is_name, is_operator, tokenize


def code_texts(source: str) -> list[str]:
    return [token.text for token in compiled(tokenize(source))]


class TokenizeTest(unittest.TestCase):
    def test_operators_use_maximal_munch(self) -> None:
        self.assertEqual(code_texts("a<<=b<=c<d"), ["a", "<<=", "b", "<=", "c", "<", "d"])

    def test_positions_are_one_based(self) -> None:
        tokens = tokenize("int x;\n  y == z;")
        equals = next(token for token in tokens if token.text == "==")
        self.assertEqual((equals.line, equals.column, equals.offset), (2, 5, 11))

    def test_comments_are_comment_tokens(self) -> None:
        tokens = tokenize("a // x < y\n/* p && q */ b")
        self.assertEqual(
            [(token.kind, token.text) for token in tokens],
            [
                (TokenKind.IDENTIFIER, "a"),
                (TokenKind.COMMENT, "// x < y"),
                (TokenKind.COMMENT, "/* p && q */"),
                (TokenKind.IDENTIFIER, "b"),
            ],
        )

    def test_string_and_char_literals_hide_operators(self) -> None:
        source = 'f("a < \\"b\\"", \'<\')'
        self.assertEqual(code_texts(source), ["f", "(", '"a < \\"b\\""', ",", "'<'", ")"])

    def test_raw_string_literal(self) -> None:
        self.assertEqual(code_texts('x = R"tag(a < ")" > b)tag";'), ["x", "=", 'R"tag(a < ")" > b)tag"', ";"])

    def test_prefixed_literals(self) -> None:
        self.assertEqual(code_texts("u8\"a+b\" L'+'"), ['u8"a+b"', "L'+'"])

    def test_a_preprocessor_directive_is_one_token_up_to_the_end_of_its_last_line(self) -> None:
        tokens = tokenize("#include <vector>\n  #define F(a) \\\n  a + 1\nx + y")
        self.assertEqual(
            [(token.kind, token.text) for token in tokens[:3]],
            [
                (TokenKind.DIRECTIVE, "#include <vector>"),
                (TokenKind.DIRECTIVE, "#define F(a) \\\n  a + 1"),
                (TokenKind.IDENTIFIER, "x"),
            ],
        )
        self.assertEqual((tokens[1].line, tokens[1].column, tokens[2].line), (2, 3, 4))

    def test_a_hash_that_does_not_start_its_line_is_an_operator(self) -> None:
        self.assertEqual([token.kind for token in tokenize("a # b")][1], TokenKind.OPERATOR)

    def test_the_compiled_tokens_are_neither_comments_nor_directives(self) -> None:
        self.assertEqual(code_texts("#if X > 1\nx + y // sum\n#endif\n/* end */"), ["x", "+", "y"])

    def test_numbers_include_exponent_signs_and_separators(self) -> None:
        self.assertEqual(code_texts("1e-5 + 0x1p+3 - 1'000"), ["1e-5", "+", "0x1p+3", "-", "1'000"])

    def test_token_kinds(self) -> None:
        kinds = [token.kind for token in tokenize("a 1 \"s\" 'c' +")]
        self.assertEqual(
            kinds,
            [TokenKind.IDENTIFIER, TokenKind.NUMBER, TokenKind.STRING, TokenKind.CHAR, TokenKind.OPERATOR],
        )


class ProgressTest(unittest.TestCase):
    """A step of the scanner that does not move on is an error, not an endless loop that fills the memory."""

    def scan(self, *offsets: int) -> None:
        steps = iter(offsets)

        def step(scanner: object) -> None:
            scanner.offset = next(steps)  # type: ignore[attr-defined]

        with mock.patch.object(lexer._Scanner, "scan_one", step):
            tokenize("a + b")

    def test_a_step_that_stays_where_it_is_ends_the_scan(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "the lexer did not move on from offset 0"):
            self.scan(0, 5)

    def test_a_step_that_goes_back_ends_the_scan(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "the lexer did not move on from offset 3"):
            self.scan(3, 1, 5)

    def test_steps_that_move_on_scan_to_the_end(self) -> None:
        self.scan(1, 2, 5)


class TokenAtTest(unittest.TestCase):
    def test_the_first_token_is_asked_about_as_any_other(self) -> None:
        self.assertTrue(is_operator(tokenize("* a"), 0, "*", "&"))
        self.assertTrue(is_name(tokenize("a *"), 0, "a", "b"))

    def test_the_last_token_is_asked_about_as_any_other(self) -> None:
        self.assertTrue(is_operator(tokenize("a *"), 1, "*"))
        self.assertTrue(is_name(tokenize("* a"), 1, "a"))

    def test_no_token_stands_before_the_first_or_after_the_last(self) -> None:
        tokens = tokenize("* a *")
        self.assertFalse(is_operator(tokens, -1, "*"))
        self.assertFalse(is_operator(tokens, 3, "*"))
        self.assertFalse(is_name(tokenize("a * a"), -1, "a"))
        self.assertFalse(is_name(tokenize("a * a"), 3, "a"))

    def test_an_identifier_is_one_whatever_its_name_and_only_where_a_token_stands(self) -> None:
        tokens = tokenize("return a * 2")
        self.assertEqual(
            [is_identifier(tokens, index) for index in range(-1, 5)], [False, True, True, False, False, False]
        )

    def test_a_token_of_another_kind_or_text_is_not_the_one_asked_for(self) -> None:
        tokens = tokenize('a * "*"')
        self.assertFalse(is_operator(tokens, 0, "a"))
        self.assertFalse(is_operator(tokens, 1, "&"))
        self.assertFalse(is_operator(tokens, 2, '"*"'))
        self.assertFalse(is_name(tokens, 1, "*"))
        self.assertFalse(is_name(tokens, 0, "b"))


class BranchPointsTest(unittest.TestCase):
    def test_each_conditional_directive_is_found_before_the_compiled_token_that_follows_it(self) -> None:
        source = "a\n#if X\nb c\n#else\nd\n#endif\ne"
        self.assertEqual(branch_points(tokenize(source)), {1: ["if"], 3: ["else"], 4: ["endif"]})

    def test_every_spelling_of_a_conditional_is_one_of_three_points(self) -> None:
        source = "#ifdef A\n#ifndef B\n#elif C\n#elifdef D\n#elifndef E\n#  endif\n#endif\nx"
        self.assertEqual(branch_points(tokenize(source)), {0: ["if", "if", "else", "else", "else", "endif", "endif"]})

    def test_other_directives_and_comments_are_no_branch_points(self) -> None:
        source = "#include <if>\n#define endif 1\n#pragma once\n// #if\n#\nx\n# if Y\n#endif"
        self.assertEqual(branch_points(tokenize(source)), {1: ["if", "endif"]})

    def test_a_directive_in_a_comment_is_counted_as_neither_a_point_nor_a_token(self) -> None:
        self.assertEqual(branch_points(tokenize("a /* b */ c\n#if X\nd")), {2: ["if"]})


if __name__ == "__main__":
    unittest.main()
