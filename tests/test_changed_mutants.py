import contextlib
import importlib.util
import io
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

from tests.tools import commit, git, load_tool

changed_mutants = load_tool("changed_mutants")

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
    return list(changed_mutants.patterns("mutant_strain/runner.py", SOURCE, set(lines)))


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
        self.assertEqual(patterns(7), ["mutant_strain.runner.x_first__mutmut_*"])

    def test_a_changed_method_carries_its_class(self) -> None:
        self.assertEqual(patterns(21), ["mutant_strain.runner.xǁRunnerǁrun__mutmut_*"])

    def test_an_async_method_counts(self) -> None:
        self.assertEqual(patterns(24), ["mutant_strain.runner.xǁRunnerǁwait__mutmut_*"])

    def test_a_nested_function_belongs_to_the_function_around_it(self) -> None:
        self.assertEqual(patterns(13), ["mutant_strain.runner.x_second__mutmut_*"])

    def test_a_changed_decorator_belongs_to_its_function(self) -> None:
        self.assertEqual(patterns(10), ["mutant_strain.runner.x_second__mutmut_*"])

    def test_code_outside_every_function_has_no_mutants(self) -> None:
        self.assertEqual(patterns(1, 3, 18), [])

    def test_each_changed_function_is_named_once_in_source_order(self) -> None:
        self.assertEqual(
            patterns(21, 20, 6),
            ["mutant_strain.runner.x_first__mutmut_*", "mutant_strain.runner.xǁRunnerǁrun__mutmut_*"],
        )

    def test_the_last_line_of_a_function_is_part_of_it(self) -> None:
        self.assertEqual(patterns(14), ["mutant_strain.runner.x_second__mutmut_*"])
        self.assertEqual(patterns(15), [])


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


# Where mutmut is told what to mutate, and so where the tool looks for changed functions.
SETTINGS = '[tool.mutmut]\nsource_paths = ["package/"]\n'
MODULE = "def f():\n    return 1\n\n\ndef g():\n    return 2\n\n\ndef h():\n    return 3\n"


class MainTest(unittest.TestCase):
    def named_since(self, before: Mapping[str, str | None], after: Mapping[str, str | None]) -> list[str]:
        """What the tool prints for the change from `before` to `after`, run from the repository's root."""
        with tempfile.TemporaryDirectory() as folder:
            repository = Path(folder)
            git(repository, "init", "--quiet")
            base = commit(repository, {"pyproject.toml": SETTINGS, **before})
            commit(repository, after)
            printed = io.StringIO()
            with contextlib.chdir(repository), contextlib.redirect_stdout(printed):
                self.assertEqual(changed_mutants.main([base]), 0)
        return printed.getvalue().splitlines()

    def test_the_changed_functions_of_every_changed_module_are_named_one_to_a_line(self) -> None:
        before = {"package/a.py": MODULE, "package/b.py": "X = 1\n"}
        after = {"package/a.py": MODULE.replace("return 2", "return 4"), "package/b.py": "def k():\n    pass\n"}
        self.assertEqual(self.named_since(before, after), ["package.a.x_g__mutmut_*", "package.b.x_k__mutmut_*"])

    def test_a_deleted_module_and_a_changed_test_name_nothing(self) -> None:
        before = {"package/gone.py": "def f():\n    pass\n", "tests/test_a.py": "def test():\n    pass\n"}
        after = {"package/gone.py": None, "tests/test_a.py": "def test():\n    assert True\n"}
        self.assertEqual(self.named_since(before, after), [])

    def test_only_the_folders_that_mutmut_mutates_are_looked_at(self) -> None:
        before = {"package/a.py": MODULE, "tools/a.py": MODULE}
        after = {"tools/a.py": MODULE.replace("return 2", "return 4")}
        self.assertEqual(self.named_since(before, after), [])

    def test_a_module_that_moved_names_the_functions_that_changed_in_it_and_no_others(self) -> None:
        # A renamed package moves every module. Each one read as a new file would name every function of the project.
        before = {"former/a.py": MODULE}
        after = {"former/a.py": None, "package/a.py": MODULE.replace("return 2", "return 4")}
        self.assertEqual(self.named_since(before, after), ["package.a.x_g__mutmut_*"])

    def test_a_module_that_only_moved_names_nothing(self) -> None:
        before = {"former/a.py": MODULE}
        after = {"former/a.py": None, "package/a.py": MODULE}
        self.assertEqual(self.named_since(before, after), [])

    def test_a_new_module_names_all_its_functions(self) -> None:
        self.assertEqual(
            self.named_since({}, {"package/new.py": MODULE}),
            ["package.new.x_f__mutmut_*", "package.new.x_g__mutmut_*", "package.new.x_h__mutmut_*"],
        )


if __name__ == "__main__":
    unittest.main()
