"""What the compiler's diagnostics say about a mutant that does not build."""

import re

from .compile_time import error_messages

# How GCC, `[-Werror=parentheses]`, and Clang, `[-Werror,-Wlogical-op-parentheses]`, end the message of a warning that
# the build turns into an error; `[-Werror]` alone is a warning with no option of its own.
PROMOTED_WARNING = re.compile(r"\[-Werror(?:[=,](?:-W)?(?P<name>[^\]]+))?\]$")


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
