"""`tools/rename_project.py` gives the project another name: tried here on a small project, and on a copy of this one."""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.tools import commit, git, load_tool

rename_project = load_tool("rename_project")

ROOT = Path(__file__).resolve().parent.parent
PICTURE = b"\x89PNG\0a picture that shows old_name"
# What this project is renamed to: the tool refuses a name that a file already holds, and this file is one of them,
# so the name is put together here and written nowhere.
ANOTHER_NAME = "_".join(["another", "name", "for", "it"])
PROJECT: dict[str, str | bytes | None] = {
    "pyproject.toml": '[project]\nname = "old_name"\n\n[project.scripts]\nold_name = "old_name.cli:main"\n',
    "old_name/__init__.py": "NAME = __name__\n",
    "old_name/cli.py": "def main() -> int:\n    return 0\n",
    "tests/test_cli.py": "from old_name.cli import main\n",
    "tests/fixtures/project/old_name.toml": "exclude = []\n",
    "README.md": "# old_name\n\nRun `old_name run`, which reads `old_name.toml`.\n",
    "docs/old_name.png": PICTURE,
    "docs/screen.png": b"\x89PNG\0a picture of the screen",
    "tests/fixtures/data.bin": b"\0\1\2",
    "tools/former_names.txt": "older\n",
}


class RenameTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        git(self.root, "init", "--quiet")
        commit(self.root, PROJECT)

    def text(self, name: str) -> str:
        return (self.root / name).read_text(encoding="utf-8")

    def tracked(self) -> list[str]:
        return git(self.root, "ls-files").splitlines()

    def test_the_name_is_read_from_the_project_table(self) -> None:
        self.assertEqual(rename_project.current_name(self.root), "old_name")

    def test_every_text_file_says_the_new_name(self) -> None:
        rename_project.rename(self.root, "new_name")
        self.assertEqual(
            self.text("pyproject.toml"),
            '[project]\nname = "new_name"\n\n[project.scripts]\nnew_name = "new_name.cli:main"\n',
        )
        self.assertEqual(self.text("README.md"), "# new_name\n\nRun `new_name run`, which reads `new_name.toml`.\n")
        self.assertEqual(self.text("tests/test_cli.py"), "from new_name.cli import main\n")

    def test_the_files_and_folders_that_carry_the_name_move(self) -> None:
        rename_project.rename(self.root, "new_name")
        self.assertEqual(
            self.tracked(),
            [
                "README.md",
                "docs/new_name.png",
                "docs/screen.png",
                "new_name/__init__.py",
                "new_name/cli.py",
                "pyproject.toml",
                "tests/fixtures/data.bin",
                "tests/fixtures/project/new_name.toml",
                "tests/test_cli.py",
                "tools/former_names.txt",
            ],
        )

    def test_what_git_does_not_track_in_the_package_moves_with_it(self) -> None:
        # A folder left behind with only a bytecode cache in it would still import, as an empty package.
        cache = self.root / "old_name" / "__pycache__"
        cache.mkdir()
        (cache / "cli.pyc").write_bytes(b"\0")
        rename_project.rename(self.root, "new_name")
        self.assertFalse((self.root / "old_name").exists())
        self.assertTrue((self.root / "new_name" / "__pycache__" / "cli.pyc").is_file())

    def test_the_whole_change_is_staged_as_moves(self) -> None:
        rename_project.rename(self.root, "new_name")
        staged = git(self.root, "diff", "--cached", "--name-status", "--find-renames")
        self.assertIn("R100\told_name/cli.py\tnew_name/cli.py", staged.splitlines())
        self.assertEqual(git(self.root, "diff", "--name-only"), "")

    def test_a_file_that_is_not_text_keeps_its_content(self) -> None:
        rename_project.rename(self.root, "new_name")
        self.assertEqual((self.root / "docs" / "new_name.png").read_bytes(), PICTURE)

    def test_the_files_that_may_still_show_the_name_are_reported(self) -> None:
        # One that carried the name, and every picture: a screenshot shows the name without holding the word.
        done = rename_project.rename(self.root, "new_name")
        self.assertEqual(done.not_text, ["docs/new_name.png", "docs/screen.png"])

    def test_the_result_tells_what_changed(self) -> None:
        done = rename_project.rename(self.root, "new_name")
        self.assertEqual(done.old, "old_name")
        self.assertEqual(done.rewritten, ["README.md", "pyproject.toml", "tests/test_cli.py"])
        self.assertEqual(
            done.moved,
            [
                ("docs/old_name.png", "docs/new_name.png"),
                ("old_name", "new_name"),
                ("tests/fixtures/project/old_name.toml", "tests/fixtures/project/new_name.toml"),
            ],
        )

    def test_the_old_name_joins_the_former_names(self) -> None:
        rename_project.rename(self.root, "new_name")
        self.assertEqual(self.text("tools/former_names.txt"), "older\nold_name\n")

    def test_a_name_that_was_used_before_leaves_the_former_names(self) -> None:
        rename_project.rename(self.root, "older")
        self.assertEqual(self.text("tools/former_names.txt"), "old_name\n")

    def test_a_second_rename_brings_the_project_back(self) -> None:
        rename_project.rename(self.root, "new_name")
        git(self.root, "commit", "--quiet", "--message", "renamed")
        rename_project.rename(self.root, "old_name")
        for name, content in PROJECT.items():
            if isinstance(content, str) and name != "tools/former_names.txt":
                with self.subTest(file=name):
                    self.assertEqual(self.text(name), content)

    def test_a_name_must_work_as_a_package_a_command_and_a_distribution(self) -> None:
        for name in ("New-Name", "new-name", "NewName", "2new", "new name", "class", "", "_new"):
            with self.subTest(name=name):
                self.assertEqual(
                    rename_project.refusal(self.root, name),
                    f"{name!r} cannot name the package, the command and the distribution alike: use lower-case "
                    "letters, digits and underscores, with a letter first",
                )

    def test_the_name_it_has_is_refused(self) -> None:
        self.assertEqual(rename_project.refusal(self.root, "old_name"), "the project is already named old_name")

    def test_a_name_that_the_project_already_holds_is_refused(self) -> None:
        # Every occurrence of the name is replaced, so the next rename would change the other use as well.
        self.assertEqual(
            rename_project.refusal(self.root, "fixtures"),
            "fixtures already occurs in tests/fixtures/data.bin: a later rename could not tell the project's name "
            "from it",
        )
        self.assertEqual(
            rename_project.refusal(self.root, "main"),
            "main already occurs in old_name/cli.py: a later rename could not tell the project's name from it",
        )
        self.assertIsNotNone(rename_project.refusal(self.root, "name"))

    def test_changes_that_are_not_committed_are_refused(self) -> None:
        (self.root / "README.md").write_text("# old_name, edited\n", encoding="utf-8")
        self.assertEqual(
            rename_project.refusal(self.root, "new_name"),
            "the working tree has changes that are not committed: commit them first, so that the rename can be "
            "looked at, and undone, by itself",
        )

    def test_a_good_name_is_not_refused(self) -> None:
        self.assertIsNone(rename_project.refusal(self.root, "new_name"))
        self.assertIsNone(rename_project.refusal(self.root, "older"))

    def run_main(self, *arguments: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.chdir(self.root), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = rename_project.main(list(arguments))
        return status, out.getvalue(), err.getvalue()

    def test_the_command_renames_and_says_what_is_left_to_do(self) -> None:
        status, out, err = self.run_main("new_name")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(rename_project.current_name(self.root), "new_name")
        self.assertIn("old_name is now new_name: 3 files rewritten, 3 files or folders moved", out)
        self.assertIn("    docs/new_name.png\n    docs/screen.png", out)
        self.assertNotIn("data.bin", out)
        for step in ("git diff --cached", "git reset --hard", "pip install -e .", "GitHub", "PyPI"):
            with self.subTest(step=step):
                self.assertIn(step, out)

    def asks_for_the_formatter(self, name: str) -> None:
        status, out, _ = self.run_main(name)
        self.assertEqual(status, 0)
        self.assertIn("\n- Format the code again", out)
        self.assertIn(": ruff format .\n", out)

    # The formatter breaks a line by its length, so a longer or a shorter name moves the breaks around it.
    def test_a_longer_name_asks_for_the_formatter(self) -> None:
        self.asks_for_the_formatter("a_much_longer_name")

    def test_a_shorter_name_asks_for_the_formatter(self) -> None:
        self.asks_for_the_formatter("short")

    def test_a_name_of_the_same_length_leaves_the_formatting_as_it_is(self) -> None:
        _, out, _ = self.run_main("new_name")
        self.assertNotIn("ruff format", out)

    def test_the_command_refuses_with_the_reason_and_changes_nothing(self) -> None:
        status, out, err = self.run_main("New-Name")
        self.assertEqual((status, out), (2, ""))
        self.assertIn("rename_project: 'New-Name' cannot name the package", err)
        self.assertEqual(git(self.root, "status", "--porcelain"), "")


@unittest.skipUnless((ROOT / ".git").exists(), "needs the git checkout, for the list of the project's files")
class ThisProjectTest(unittest.TestCase):
    """The proof that the name is easy to change: a copy of this project is renamed, and then runs and passes."""

    copy: Path
    old: str
    before: str

    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.copy = Path(folder.name)
        for name in git(ROOT, "ls-files").splitlines():
            if (ROOT / name).is_file():
                (cls.copy / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / name, cls.copy / name)
        git(cls.copy, "init", "--quiet")
        git(cls.copy, "add", "--all")
        git(cls.copy, "commit", "--quiet", "--message", "as it is")
        cls.before = git(cls.copy, "rev-parse", "HEAD")
        cls.old = rename_project.current_name(cls.copy)
        rename_project.rename(cls.copy, ANOTHER_NAME)
        git(cls.copy, "commit", "--quiet", "--message", "renamed")

    def run_in_the_copy(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        environment = {**os.environ, "PYTHONPATH": str(self.copy)}
        command = [sys.executable, *arguments]
        return subprocess.run(command, cwd=self.copy, env=environment, capture_output=True, text=True, check=False)

    def test_no_file_and_no_path_holds_the_old_name(self) -> None:
        holders = git(self.copy, "grep", "--files-with-matches", "--fixed-strings", "-I", self.old).splitlines()
        self.assertEqual(holders, ["tools/former_names.txt"])
        self.assertEqual([name for name in git(self.copy, "ls-files").splitlines() if self.old in name], [])

    def test_the_renamed_project_runs_under_its_new_name(self) -> None:
        result = self.run_in_the_copy("-m", ANOTHER_NAME, "--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, rf"^{ANOTHER_NAME} \S+")

    def test_the_rename_changes_no_function_that_the_mutation_job_would_test(self) -> None:
        # The package moves and no line of it changes, so the job that mutation tests the functions a change
        # touches finds none. Were every module read as new, it would find all of them.
        result = self.run_in_the_copy("tools/changed_mutants.py", self.before)
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_the_renamed_project_passes_the_tests_of_its_name(self) -> None:
        result = self.run_in_the_copy("-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_name.py")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
