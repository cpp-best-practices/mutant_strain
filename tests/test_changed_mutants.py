import contextlib
import importlib.util
import io
import subprocess
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

TOOL = Path(__file__).resolve().parent.parent / "tools" / "changed_mutants.py"


def load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("changed_mutants", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


changed_mutants = load_tool()

SOURCE = """\
import os

LIMIT = 3


def first(value: int) -> int:
    return value + 1


@decorated
def second(value: int) -> int:
    def inner() -> int:
        return value
    return inner()


class Runner:
    retries = 2

    def run(self) -> int:
        return first(LIMIT)

    async def wait(self) -> None:
        pass
"""


def patterns(*lines: int) -> list[str]:
    return list(changed_mutants.patterns("strain/runner.py", SOURCE, set(lines)))


class ChangedLinesTest(unittest.TestCase):
    def test_an_added_or_changed_hunk_touches_its_new_lines(self) -> None:
        diff = "diff --git a/f.py b/f.py\n@@ -3 +3,2 @@ def f():\n-a\n+b\n+c\n@@ -10,2 +11 @@\n-d\n-e\n+f\n"
        self.assertEqual(changed_mutants.changed_lines(diff), {3, 4, 11})

    def test_a_deletion_touches_the_lines_around_it(self) -> None:
        self.assertEqual(changed_mutants.changed_lines("@@ -7,2 +6,0 @@ def f():\n-a\n-b\n"), {6, 7})

    def test_no_hunk_touches_nothing(self) -> None:
        self.assertEqual(changed_mutants.changed_lines(""), set())


class PatternsTest(unittest.TestCase):
    def test_a_changed_function_is_named_as_mutmut_names_its_mutants(self) -> None:
        self.assertEqual(patterns(7), ["strain.runner.x_first__mutmut_*"])

    def test_a_changed_method_carries_its_class(self) -> None:
        self.assertEqual(patterns(21), ["strain.runner.xǁRunnerǁrun__mutmut_*"])

    def test_an_async_method_counts(self) -> None:
        self.assertEqual(patterns(24), ["strain.runner.xǁRunnerǁwait__mutmut_*"])

    def test_a_nested_function_belongs_to_the_function_around_it(self) -> None:
        self.assertEqual(patterns(13), ["strain.runner.x_second__mutmut_*"])

    def test_a_changed_decorator_belongs_to_its_function(self) -> None:
        self.assertEqual(patterns(10), ["strain.runner.x_second__mutmut_*"])

    def test_code_outside_every_function_has_no_mutants(self) -> None:
        self.assertEqual(patterns(1, 3, 18), [])

    def test_each_changed_function_is_named_once_in_source_order(self) -> None:
        self.assertEqual(
            patterns(21, 20, 6), ["strain.runner.x_first__mutmut_*", "strain.runner.xǁRunnerǁrun__mutmut_*"]
        )

    def test_the_last_line_of_a_function_is_part_of_it(self) -> None:
        self.assertEqual(patterns(14), ["strain.runner.x_second__mutmut_*"])
        self.assertEqual(patterns(15), [])


def git(repository: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=strain", "-c", "user.email=strain@example.com")
    command = ["git", "-C", str(repository), *identity, *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def commit(repository: Path, files: Mapping[str, str | None]) -> str:
    """Commits `files` (None deletes one) and returns the commit."""
    for name, text in files.items():
        path = repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True) if text is None else path.write_text(text, encoding="utf-8")
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", "change")
    return git(repository, "rev-parse", "HEAD")


@unittest.skipUnless(importlib.util.find_spec("mutmut"), "needs mutmut")
class MutmutNamesTest(unittest.TestCase):
    """A pattern in a naming that mutmut no longer uses would match no mutant, and the job would test nothing."""

    def test_functions_and_methods_carry_the_names_the_installed_mutmut_gives_them(self) -> None:
        from mutmut.mutation.trampoline_templates import mangle_function_name

        source = "def free():\n    pass\n\n\nclass Box:\n    def method(self):\n        pass\n"
        self.assertEqual(
            [name for name, _ in changed_mutants.functions(source)],
            [mangle_function_name(name="free", class_name=None), mangle_function_name(name="method", class_name="Box")],
        )


class MainTest(unittest.TestCase):
    def named_since(self, before: Mapping[str, str | None], after: Mapping[str, str | None]) -> list[str]:
        """What the tool prints for the change from `before` to `after`, run from the repository's root."""
        with tempfile.TemporaryDirectory() as folder:
            repository = Path(folder)
            git(repository, "init", "--quiet")
            base = commit(repository, {"README.md": "", **before})
            commit(repository, after)
            printed = io.StringIO()
            with contextlib.chdir(repository), contextlib.redirect_stdout(printed):
                self.assertEqual(changed_mutants.main([base]), 0)
        return printed.getvalue().splitlines()

    def test_the_changed_functions_of_every_changed_module_are_named_one_to_a_line(self) -> None:
        before = {"strain/a.py": "def f():\n    return 1\n\n\ndef g():\n    return 2\n", "strain/b.py": "X = 1\n"}
        after = {
            "strain/a.py": "def f():\n    return 1\n\n\ndef g():\n    return 3\n",
            "strain/b.py": "def h():\n    pass\n",
        }
        self.assertEqual(self.named_since(before, after), ["strain.a.x_g__mutmut_*", "strain.b.x_h__mutmut_*"])

    def test_a_deleted_module_and_a_changed_test_name_nothing(self) -> None:
        before = {"strain/gone.py": "def f():\n    pass\n", "tests/test_a.py": "def test():\n    pass\n"}
        after = {"strain/gone.py": None, "tests/test_a.py": "def test():\n    assert True\n"}
        self.assertEqual(self.named_since(before, after), [])


if __name__ == "__main__":
    unittest.main()
