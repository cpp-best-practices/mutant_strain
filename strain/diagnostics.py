"""What the compiler's diagnostics say about a mutant that does not build."""

import re

from .compile_time import COLOR_ESCAPE, error_messages

# How GCC, `[-Werror=parentheses]`, and Clang, `[-Werror,-Wlogical-op-parentheses]`, end the message of a warning that
# the build turns into an error; `[-Werror]` alone is a warning with no option of its own.
PROMOTED_WARNING = re.compile(r"\[-Werror(?:[=,](?:-W)?(?P<name>[^\]]+))?\]$")
# An error as GCC, Clang, their linkers and Ninja report one: after a place in a file, `a.cpp:3:5: error:`, or after
# the name of the program, `collect2: error:`; and one of CMake, when the build runs it again. A program that the
# build runs can print the word too: a sanitizer's `a.cpp:3:5: runtime error:`, or a test framework's
# `a.cpp(3): error: check failed`, which is not in this form.
TOOLCHAIN_ERROR = re.compile(
    r"^(?:\S+:\d+(?::\d+)?|[\w.+/-]+): (?:fatal |internal compiler )?error: |^CMake Error", re.MULTILINE
)


def is_rejected_by_the_toolchain(output: str) -> bool:
    """Whether a compiler, a linker or the build tool reports an error in what a failed build printed.

    When none does, a step that runs something failed, such as a test the build runs once its program is linked.
    """
    return TOOLCHAIN_ERROR.search(COLOR_ESCAPE.sub("", output)) is not None


def rejecting_warnings(diagnostics: str) -> list[str]:
    """The warnings the build treats as errors, when they are all that fails it; none when anything else does.

    A mutant that only such a warning rejects is valid code that the project's own build would not accept, which is
    not the same as code that does not compile.
    """
    warnings: list[str] = []
    for error in error_messages(diagnostics):
        promoted = PROMOTED_WARNING.search(error)
        if promoted is None:
            return []
        name = promoted.group("name")
        warnings.append("-Werror" if name is None else f"-Werror={name}")
    return list(dict.fromkeys(warnings))
