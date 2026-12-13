import unittest

from strain.diagnostics import rejecting_warnings

GCC_PARENTHESES = """/src/all.cpp: In function ‘bool all(bool, bool, bool)’:
/src/all.cpp:1:50: error: suggest parentheses around ‘&&’ within ‘||’ [-Werror=parentheses]
    1 | bool all(bool a, bool b, bool c) { return a || b && c; }
      |                                                ~~^~~~
cc1plus: all warnings being treated as errors
ninja: build stopped: subcommand failed.
"""
GCC_TWO_WARNINGS = (
    GCC_PARENTHESES
    + "/src/all.cpp:2:37: error: comparison of integer expressions of different signedness: ‘unsigned int’ and ‘int’"
    " [-Werror=sign-compare]\n/src/other.cpp:1:50: error: suggest parentheses around ‘&&’ within ‘||’"
    " [-Werror=parentheses]\n"
)
CLANG_PARENTHESES = """/src/all.cpp:1:50: error: '&&' within '||' [-Werror,-Wlogical-op-parentheses]
    1 | bool all(bool a, bool b, bool c) { return a || b && c; }
      |                                             ~~ ~~^~~~
1 error generated.
"""
GCC_UNNAMED_WARNING = "/src/all.cpp:3:1: error: something the compiler has no option for [-Werror]\n"
COLORED = "/src/all.cpp:1:50: \x1b[01;31m\x1b[Kerror: \x1b[m\x1b[Ksuggest parentheses [\x1b[01;31m\x1b[K-Werror=parentheses\x1b[m\x1b[K]\n"
INVALID_AS_WELL = GCC_PARENTHESES + "/src/all.cpp:4:26: error: expected primary-expression before ‘;’ token\n"
ONLY_INVALID = "/src/all.cpp:4:26: error: expected primary-expression before ‘;’ token\n"
# An option that merely names -Werror in its text is no promoted warning.
MENTIONS_WERROR = (
    "/src/all.cpp:4:26: error: ‘x’ was not declared in this scope; did you mean [-Werror=parentheses] ‘y’?\n"
)


class RejectingWarningsTest(unittest.TestCase):
    def test_a_build_that_fails_only_for_warnings_treated_as_errors_names_them(self) -> None:
        cases = {
            "gcc": (GCC_PARENTHESES, ["-Werror=parentheses"]),
            "each warning once, in order": (GCC_TWO_WARNINGS, ["-Werror=parentheses", "-Werror=sign-compare"]),
            "clang": (CLANG_PARENTHESES, ["-Werror=logical-op-parentheses"]),
            "a warning without an option of its own": (GCC_UNNAMED_WARNING, ["-Werror"]),
            "colored diagnostics": (COLORED, ["-Werror=parentheses"]),
        }
        for name, (diagnostics, warnings) in cases.items():
            with self.subTest(name):
                self.assertEqual(rejecting_warnings(diagnostics), warnings)

    def test_one_other_error_makes_the_mutant_invalid(self) -> None:
        for diagnostics in (INVALID_AS_WELL, ONLY_INVALID, MENTIONS_WERROR, "ninja: build stopped\n", ""):
            with self.subTest(diagnostics=diagnostics):
                self.assertEqual(rejecting_warnings(diagnostics), [])


if __name__ == "__main__":
    unittest.main()
