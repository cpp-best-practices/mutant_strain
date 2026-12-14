import unittest

from mutant_strain.diagnostics import is_rejected_by_the_toolchain, rejecting_warnings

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


# What Ninja and Make print when a test that runs as a step of the build fails: no compiler or linker speaks.
NINJA_POST_BUILD_TEST_FAILS = """[3/4] Linking CXX executable other_tests
[4/4] Linking CXX executable sample_tests; Running the unit tests
FAILED: [code=1] sample_tests
: && /usr/bin/c++ --coverage -g CMakeFiles/sample_tests.dir/tests/sample_tests.cpp.o -o sample_tests libsample.a \
&& cd /build && /build/sample_tests
ninja: build stopped: subcommand failed.
"""
MAKE_POST_BUILD_TEST_FAILS = """[ 50%] Linking CXX executable sample_tests
Running the unit tests
gmake[2]: *** [CMakeFiles/sample_tests.dir/build.make:104: sample_tests] Error 1
gmake[2]: *** Deleting file 'sample_tests'
gmake: *** [Makefile:101: all] Error 2
"""
SANITIZER_STOPS_THE_TEST = """FAILED: [code=1] sample_tests
/src/sample.cpp:13:49: runtime error: division by zero
==1848566==ERROR: AddressSanitizer: FPE on unknown address 0x575cb5aabbbc (pc 0x575cb5aabbbc T0)
ninja: build stopped: subcommand failed.
"""
LINKER_FAILS = """FAILED: [code=1] sample_tests
/usr/bin/ld: sample_tests.cpp:6:(.text+0x132): undefined reference to `add(int, int)'
collect2: error: ld returned 1 exit status
"""
# Test frameworks report a failed check with words of their own, which a build that runs the tests prints too.
BOOST_TEST_CHECK_FAILS = """Running 1 test case...
tests/sample_tests.cpp(12): error: in "adds": check add(2, 3) == 5 has failed [-1 != 5]

*** 1 failure is detected in the test module "sample"
gmake[2]: *** [CMakeFiles/sample_tests.dir/build.make:104: sample_tests] Error 201
"""
DOCTEST_CHECK_FAILS = "tests/sample_tests.cpp:12: ERROR: CHECK( add(2, 3) == 5 ) is NOT correct!\n"
A_TEST_PRINTS_THE_WORD = "expected no error: got -1\nFAILED: [code=1] sample_tests\n"
COMPILER_CRASHES = "src/sample.cpp:3:1: internal compiler error: Segmentation fault\n"
COMPILER_STOPS_EARLY = "src/sample.cpp:1:10: fatal error: missing.hpp: No such file or directory\n"
WITHOUT_COLUMNS = "src/sample.cpp:3: error: 'lhs' was not declared in this scope\n"
LLD_FAILS = "ld.lld: error: undefined symbol: add(int, int)\n"
CLANG_LINKER_FAILS = "clang++: error: linker command failed with exit code 1 (use -v to see invocation)\n"
CMAKE_FAILS = "CMake Error at CMakeLists.txt:3 (add_library):\n  Cannot find source file: missing.cpp\n"
NINJA_FAILS = "ninja: error: loading 'build.ninja': No such file or directory\n"
# What GCC prints with -fdiagnostics-color=always, as a build that CMake configured for a terminal does.
IN_COLOR = (
    "\x1b[01m\x1b[Ksrc/sample.cpp:3:19:\x1b[m\x1b[K \x1b[01;31m\x1b[Kerror: \x1b[m\x1b[K"
    "expected primary-expression before \x1b[01m\x1b[K'\x1b[m\x1b[K;\x1b[01m\x1b[K'\x1b[m\x1b[K token\n"
)


class RejectedByTheToolchainTest(unittest.TestCase):
    def test_an_error_of_the_compiler_the_linker_or_the_build_tool_rejects_the_mutant(self) -> None:
        for output in (
            ONLY_INVALID,
            GCC_PARENTHESES,
            LINKER_FAILS,
            CLANG_LINKER_FAILS,
            LLD_FAILS,
            COMPILER_CRASHES,
            COMPILER_STOPS_EARLY,
            WITHOUT_COLUMNS,
            CMAKE_FAILS,
            NINJA_FAILS,
            IN_COLOR,
        ):
            with self.subTest(output=output):
                self.assertTrue(is_rejected_by_the_toolchain(output))

    def test_a_step_that_fails_without_one_does_not(self) -> None:
        for output in (
            NINJA_POST_BUILD_TEST_FAILS,
            MAKE_POST_BUILD_TEST_FAILS,
            SANITIZER_STOPS_THE_TEST,
            BOOST_TEST_CHECK_FAILS,
            DOCTEST_CHECK_FAILS,
            A_TEST_PRINTS_THE_WORD,
            "",
        ):
            with self.subTest(output=output):
                self.assertFalse(is_rejected_by_the_toolchain(output))


if __name__ == "__main__":
    unittest.main()
