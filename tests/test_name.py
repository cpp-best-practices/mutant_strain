"""The project has one name, spelled one way. These tests keep the tree where a rename is one word replaced."""

import contextlib
import io
import re
import subprocess
import tomllib
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import mutant_strain
from mutant_strain import NAME
from mutant_strain.build import FILE_API_CLIENT
from mutant_strain.build_cache import CACHE_DIRECTORY
from mutant_strain.cli import build_parser
from mutant_strain.config import CONFIG_FILE
from mutant_strain.runner import JOURNAL_DIRECTORY, REPORT_DIRECTORY

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = Path(mutant_strain.__file__).resolve().parent
# The names the project had before, one to a line: the only file that may hold one.
FORMER_NAMES = "tools/former_names.txt"


def pyproject() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def spelled_out(text: str) -> str:
    """`text` in lower case with `_` between its words, however it joined or capitalised them."""
    return re.sub(r"[-_ ]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)).lower()


def uses(name: str, text: str) -> list[str]:
    """The lines of `text` that hold `name` as a word or words of their own, in any spelling."""
    word = re.compile(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])")
    return [line for line in text.splitlines() if word.search(spelled_out(line))]


def project_texts() -> Iterator[tuple[str, str]]:
    """Each file git tracks, as its path and what it says; of a file that is not text, the path alone."""
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], check=True, capture_output=True, text=True)
    for name in filter(None, listed.stdout.split("\0")):
        content = (ROOT / name).read_bytes() if (ROOT / name).is_file() else b""
        yield name, name + "\n" + ("" if b"\0" in content else content.decode("utf-8"))


class SpellingTest(unittest.TestCase):
    def test_words_are_found_however_they_are_joined_or_capitalised(self) -> None:
        for text in ("two_words", "two-words", "two words", "TwoWords", "twoWords", "TWO_WORDS", "Two Words"):
            with self.subTest(text=text):
                self.assertEqual(uses("two_words", f"a {text} b"), [f"a {text} b"])
                self.assertEqual(uses("words", f"a {text} b"), [f"a {text} b"])

    def test_a_word_inside_a_longer_word_is_not_found(self) -> None:
        self.assertEqual(uses("words", "passwords and wordsmith\nbywords"), [])

    def test_only_the_lines_that_hold_the_word_are_named(self) -> None:
        self.assertEqual(uses("words", "no\nthe words\nno\nWords."), ["the words", "Words."])


class OneNameTest(unittest.TestCase):
    def test_the_project_is_named_mutant_strain(self) -> None:
        self.assertEqual(NAME, "mutant_strain")

    def test_the_name_is_that_of_the_package(self) -> None:
        self.assertEqual(NAME, PACKAGE.name)

    def test_the_distribution_the_command_and_the_package_have_the_name(self) -> None:
        project = pyproject()["project"]
        self.assertEqual(project["name"], NAME)
        self.assertEqual(project["scripts"], {NAME: f"{NAME}.cli:main"})
        self.assertEqual(pyproject()["tool"]["setuptools"]["packages"], [NAME])

    def test_the_repository_has_the_name(self) -> None:
        for label, url in pyproject()["project"]["urls"].items():
            with self.subTest(url=label):
                self.assertRegex(url, rf"^https://github\.com/[^/]+/{NAME}(/|$)")

    def test_the_tools_are_pointed_at_the_package(self) -> None:
        tool = pyproject()["tool"]
        self.assertEqual(tool["mutmut"]["source_paths"], [f"{NAME}/"])
        self.assertIn(NAME, tool["coverage"]["run"]["source"])
        self.assertIn(NAME, tool["mypy"]["files"])

    def test_what_a_run_reads_and_writes_is_named_after_the_project(self) -> None:
        self.assertEqual(CONFIG_FILE, f"{NAME}.toml")
        self.assertEqual(REPORT_DIRECTORY, f"{NAME}-report")
        self.assertEqual(CACHE_DIRECTORY, f"{NAME}-cache")
        self.assertEqual(JOURNAL_DIRECTORY, f"{NAME}-journal")
        self.assertEqual(FILE_API_CLIENT, f"client-{NAME}")

    def test_the_reports_go_to_the_folder_named_after_the_project(self) -> None:
        options = build_parser().parse_args(["run", "--build-dir", "build"])
        self.assertEqual(options.report_dir, Path(f"{NAME}-report"))

    def test_the_help_names_the_command(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            build_parser().parse_args(["--help"])
        self.assertTrue(out.getvalue().startswith(f"usage: {NAME} "))

    def test_the_package_does_not_spell_its_own_name(self) -> None:
        # It takes the name from the folder it is in. So a rename moves its files and changes no line of them, and
        # the mutation job, which tests the functions a change touches, has nothing to do for one.
        for source in sorted(PACKAGE.rglob("*.py")):
            with self.subTest(file=source.name):
                self.assertNotIn(NAME, source.read_text(encoding="utf-8"))


@unittest.skipUnless((ROOT / ".git").exists(), "needs the git checkout, for the list of the project's files")
class OneSpellingTest(unittest.TestCase):
    """What `tools/rename_project.py` relies on: replacing the one word renames the project."""

    def test_the_name_is_spelled_one_way(self) -> None:
        # In camel case, with a hyphen or as two words it would be a second word to replace, and to forget.
        for path, text in project_texts():
            with self.subTest(file=path):
                self.assertEqual(uses(NAME, text.replace(NAME, ".")), [])

    def test_no_file_holds_a_name_the_project_had_before(self) -> None:
        former = (ROOT / FORMER_NAMES).read_text(encoding="utf-8").split()
        for path, text in project_texts():
            if path == FORMER_NAMES:
                continue
            for name in former:
                with self.subTest(file=path, name=name):
                    self.assertEqual(uses(name, text.replace(NAME, ".")), [])


class ReadmeCommandsTest(unittest.TestCase):
    """What a reader copies from the README must be this project's command and this project's package."""

    README = (ROOT / "README.md").read_text(encoding="utf-8")

    def test_the_run_command_is_the_installed_one(self) -> None:
        self.assertIn(f"{NAME} run --build-dir", self.README)

    def test_the_install_command_installs_this_project(self) -> None:
        self.assertIn(f'pip install "git+https://github.com/cpp-best-practices/{NAME}"', self.README)


if __name__ == "__main__":
    unittest.main()
