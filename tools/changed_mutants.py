"""Names the mutants of the functions a change touches, as the patterns `mutmut run` takes.

    python tools/changed_mutants.py <base commit>

mutmut makes thousands of mutants of a large module and each takes seconds to test, so CI cannot mutation test
every module a pull request touches. It can test the functions the pull request changed.
"""

import ast
import re
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

# A hunk header of `git diff -U0`: where the hunk starts in the new file, and how many lines it holds there.
HUNK = re.compile(r"(?m)^@@ -\S+ \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")
# What mutmut puts between the names of a class and its method.
CLASS_SEPARATOR = "ǁ"
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def changed_lines(diff: str) -> set[int]:
    """The lines of the new file that a `git diff -U0` touches; a deletion touches the lines on both sides of it."""
    lines: set[int] = set()
    for hunk in HUNK.finditer(diff):
        start, count = int(hunk["start"]), int(hunk["count"] or 1)
        lines.update(range(start, start + count) if count else (start, start + 1))
    return lines


def _extent(function: ast.FunctionDef | ast.AsyncFunctionDef) -> range:
    first = min([function.lineno, *(decorator.lineno for decorator in function.decorator_list)])
    return range(first, (function.end_lineno or function.lineno) + 1)


def functions(source: str) -> Iterator[tuple[str, range]]:
    """What mutmut calls each function and method it mutates in `source`, and the lines each one spans."""
    for node in ast.parse(source).body:
        if isinstance(node, FUNCTIONS):
            yield f"x_{node.name}", _extent(node)
        elif isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, FUNCTIONS):
                    yield f"x{CLASS_SEPARATOR}{node.name}{CLASS_SEPARATOR}{member.name}", _extent(member)


def patterns(path: str, source: str, lines: set[int]) -> Iterator[str]:
    """A pattern for the mutants of each function of `path` that holds one of `lines`."""
    module = path.removesuffix(".py").replace("/", ".")
    for name, extent in functions(source):
        if not lines.isdisjoint(extent):
            yield f"{module}.{name}__mutmut_*"


def _git(*arguments: str) -> str:
    return subprocess.run(["git", *arguments], check=True, capture_output=True, text=True).stdout


def main(argv: Sequence[str]) -> int:
    [base] = argv
    change = f"{base}...HEAD"
    for path in _git("diff", "--name-only", "--diff-filter=d", change, "--", "strain/*.py").split():
        diff = _git("diff", "-U0", change, "--", path)
        for pattern in patterns(path, Path(path).read_text(encoding="utf-8"), changed_lines(diff)):
            print(pattern)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
