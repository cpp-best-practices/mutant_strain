import unittest

from mutant_strain.compile_time import compile_time_only_lines, constexpr_function_lines, is_constant_evaluation_failure
from mutant_strain.coverage import FileCoverage, LineCoverage

SOURCE = """#include "sample.hpp"

int add(int lhs, int rhs) { return lhs + rhs; }

constexpr int square(int value) { return value * value; }

template <typename T>
consteval T twice(T value)
{
  return value + value;
}

constexpr int limit = square(3) + 1;
constexpr int table[] = { 1, 2 };
static_assert(square(3) == 9);

int pick(int value)
{
  if constexpr (sizeof(int) == 4) { return value - 1; }
  return value;
}

struct Point
{
  constexpr Point(int x, int y) : m_x{x}, m_y(y + 1) {}
  constexpr Point &operator=(const Point &) = default;
  int m_x;
  int m_y;
};
"""

GCC_STATIC_ASSERT = """sample.cpp:12:25: error: static assertion failed
   12 | static_assert(square(3) == 9);
      |               ~~~~~~~~~~^~~~
sample.cpp:12:25: note: the comparison reduces to '(1 == 9)'
"""
GCC_NOT_CONSTANT = """sample.cpp:12:22: error: non-constant condition for static assertion
sample.cpp:12:21: error: 'twice(3)' is not a constant expression
sample.cpp:7:3: note: in 'constexpr' expansion of 'twice(3)'
"""
CLANG_STATIC_ASSERT = "sample.cpp:12:15: error: static assertion failed due to requirement 'square(3) == 9'\n"
CLANG_CONSTEVAL = "sample.cpp:9:10: error: call to consteval function 'twice' is not a constant expression\n"
INVALID_EXPRESSION = """sample.cpp:9:34: error: expected ',' or '...' before '/' token
sample.cpp:13:15: error: non-constant condition for static assertion
"""
# What GCC 15.2 and Clang 24 print for a constant evaluation that goes wrong, rather than gives a wrong value: GCC
# adds a second error that says what went wrong, and Clang words the first one differently.
GCC_OUT_OF_BOUNDS = """bounds.cpp:3:31: error: non-constant condition for static assertion
bounds.cpp:2:69: error: array subscript value ‘4’ is outside the bounds of array ‘values’ of type ‘const int [3]’
bounds.cpp:1:15: note: declared here
"""
GCC_NULL_POINTER = """null.cpp:4:29: error: non-constant condition for static assertion
null.cpp:3:61: error: dereferencing a null pointer
"""
GCC_NOT_CONSTEXPR_CALL = """call.cpp:3:24: error: non-constant condition for static assertion
call.cpp:2:77: error: call to non-‘constexpr’ function ‘int runtime_only(int)’
call.cpp:1:5: note: ‘int runtime_only(int)’ declared here
"""
GCC_OUT_OF_BOUNDS_INITIALISER = """init.cpp:2:50: error: array subscript value ‘3’ is outside the bounds of array ‘values’ of type ‘const int [3]’
init.cpp:1:15: note: declared here
"""
CLANG_NOT_INTEGRAL_CONSTANT = """bounds.cpp:3:15: error: static assertion expression is not an integral constant expression
bounds.cpp:2:56: note: cannot refer to element 4 of array of 3 elements in a constant expression
bounds.cpp:3:15: note: in call to 'last(&values[0], 3)'
1 error generated.
"""
CLANG_INITIALISER = """init.cpp:3:15: error: constexpr variable 'chosen' must be initialized by a constant expression
init.cpp:2:38: note: read of dereferenced one-past-the-end pointer is not allowed in a constant expression
"""
# An invalid mutant, whose operands have no such operator; the static_assert that calls it fails as well.
GCC_INVALID_OPERANDS = """invalid.cpp:2:50: error: no match for ‘operator/’ (operand types are ‘Box’ and ‘Box’)
invalid.cpp:3:35: error: non-constant condition for static assertion
"""
CLANG_INVALID_OPERANDS = """invalid.cpp:2:50: error: invalid operands to binary expression ('Box' and 'Box')
invalid.cpp:3:15: error: static assertion expression is not an integral constant expression
2 errors generated.
"""
BUILD_FOOTER = "gmake[2]: *** [CMakeFiles/sample.dir/build.make:76: sample.cpp.o] Error 1\n"


class ConstexprFunctionLinesTest(unittest.TestCase):
    def test_spans_the_constexpr_and_consteval_functions_only(self) -> None:
        self.assertEqual(constexpr_function_lines(SOURCE), {5, 8, 9, 10, 11, 25})

    def test_the_braces_that_initialise_members_do_not_open_the_body_of_a_constructor(self) -> None:
        source = (
            "struct Wide\n"
            "{\n"
            "  constexpr Wide(int x)\n"
            "    : m_zero{0}\n"
            "    , m_x{x}\n"
            "  {\n"
            "    m_twice = x * 2;\n"
            "  }\n"
            "};\n"
        )
        self.assertEqual(constexpr_function_lines(source), {3, 4, 5, 6, 7, 8})

    def test_a_preprocessor_directive_does_not_part_an_if_from_its_constexpr(self) -> None:
        source = "int f(int a) {\n  if\n#line 9\n  constexpr (sizeof(int) == 4) { return a; }\n  return 0;\n}\n"
        self.assertEqual(constexpr_function_lines(source), set())

    def test_an_unterminated_function_spans_nothing(self) -> None:
        self.assertEqual(constexpr_function_lines("constexpr int broken(int value) { return value"), set())


class CompileTimeOnlyLinesTest(unittest.TestCase):
    def test_keeps_the_lines_of_constexpr_functions_with_operators_and_no_runtime_coverage(self) -> None:
        coverage = FileCoverage(lines={3: LineCoverage(1, 0, 0), 5: LineCoverage(0, 0, 0), 25: LineCoverage(2, 0, 0)})
        self.assertEqual(compile_time_only_lines(SOURCE, coverage, {3, 5, 10, 12, 15, 19, 25}), {5, 10})


class ConstantEvaluationFailureTest(unittest.TestCase):
    def test_a_failed_static_assert_or_constant_evaluation_is_a_detection(self) -> None:
        for diagnostics in (GCC_STATIC_ASSERT, GCC_NOT_CONSTANT, CLANG_STATIC_ASSERT, CLANG_CONSTEVAL + BUILD_FOOTER):
            with self.subTest(diagnostics=diagnostics):
                self.assertTrue(is_constant_evaluation_failure(diagnostics))

    def test_an_evaluation_that_goes_wrong_is_a_detection_with_the_reason_the_compiler_adds(self) -> None:
        for diagnostics in (
            GCC_OUT_OF_BOUNDS,
            GCC_NULL_POINTER,
            GCC_NOT_CONSTEXPR_CALL,
            GCC_OUT_OF_BOUNDS_INITIALISER,
            CLANG_NOT_INTEGRAL_CONSTANT,
            CLANG_INITIALISER,
        ):
            with self.subTest(diagnostics=diagnostics):
                self.assertTrue(is_constant_evaluation_failure(diagnostics))

    def test_invalid_code_is_not_a_detection_even_when_a_static_assert_fails_after_it(self) -> None:
        for diagnostics in (INVALID_EXPRESSION, GCC_INVALID_OPERANDS, CLANG_INVALID_OPERANDS):
            with self.subTest(diagnostics=diagnostics):
                self.assertFalse(is_constant_evaluation_failure(diagnostics))

    def test_no_diagnostics_is_not_a_detection(self) -> None:
        self.assertFalse(is_constant_evaluation_failure(BUILD_FOOTER))
        self.assertFalse(is_constant_evaluation_failure(""))


if __name__ == "__main__":
    unittest.main()
