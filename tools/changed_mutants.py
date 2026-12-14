"""Names the mutants of the functions a change touches, as the patterns `mutmut run` takes.

    python tools/changed_mutants.py <base commit>

mutmut makes thousands of mutants of a large module and each takes seconds to test, so CI cannot mutation test
every module a pull request touches. It can test the functions the pull request changed.

The modules are those of the folders mutmut mutates, `source_paths` under `[tool.mutmut]` in pyproject.toml. A
module that moved is compared with the file it was, so a package that takes another name brings in the functions
that changed with it and not every function it has.
"""

import ast
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator, Sequence
from pathlib import Path

# A hunk header of `git diff -U0`: where the hunk starts in the new file, and how many lines it holds there.
HUNK = re.compile(r"(?m)^@@ -\S+ \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")
# Where `git diff` starts on a file, and the line that names the file as it is after the change.
FILE = re.compile(r"(?m)^diff --git ")
NEW_PATH = re.compile(r"(?m)^\+\+\+ b/(?P<path>.+)$")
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


def source_folders() -> list[str]:
    """The folders mutmut mutates, as pyproject.toml in the current folder names them."""
    settings = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    return [str(folder).rstrip("/") for folder in settings["tool"]["mutmut"]["source_paths"]]


def changed_files(diff: str) -> Iterator[tuple[str, set[int]]]:
    """Each file a `git diff -U0` changes, with the lines of it that the diff touches."""
    for section in FILE.split(diff):
        path = NEW_PATH.search(section)
        if path is not None:
            yield path["path"], changed_lines(section)


def main(argv: Sequence[str]) -> int:
    [base] = argv
    folders = source_folders()
    # One diff of everything, since git finds where a file moved from only when it sees both of its places.
    options = ["--find-renames", "--diff-filter=d", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]
    for path, lines in changed_files(_git("-c", "core.quotePath=false", "diff", "-U0", *options, f"{base}...HEAD")):
        if path.endswith(".py") and any(path.startswith(f"{folder}/") for folder in folders):
            for pattern in patterns(path, Path(path).read_text(encoding="utf-8"), lines):
                print(pattern)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
