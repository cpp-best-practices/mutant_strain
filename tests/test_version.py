import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from importlib import metadata
from pathlib import Path
from unittest import mock

from mutant_strain import version
from mutant_strain.cli import main
from mutant_strain.version import checkout_commit, describe, installed_commit, package_version

COMMIT = "e18941d0e28b60fa0376031859a8f7a6e87ba1f9"


class PackageVersionTest(unittest.TestCase):
    def test_it_is_the_version_the_package_was_installed_as(self) -> None:
        self.assertEqual(package_version(), metadata.version("mutant_strain"))

    def test_a_copy_that_was_never_installed_does_not_know_its_version(self) -> None:
        with mock.patch.object(metadata, "version", side_effect=metadata.PackageNotFoundError):
            self.assertEqual(package_version(), "unknown")


class InstalledCommitTest(unittest.TestCase):
    def test_pip_records_the_commit_of_an_install_from_a_git_repository(self) -> None:
        recorded = {"url": "https://example.com/mutant_strain", "vcs_info": {"vcs": "git", "commit_id": COMMIT}}

        self.assertEqual(installed_commit(json.dumps(recorded)), "e18941d")

    def test_an_install_from_anything_else_has_none(self) -> None:
        from_a_folder = json.dumps({"url": "file:///src/mutant_strain", "dir_info": {"editable": True}})
        from_another_tool = json.dumps({"url": "https://example.com", "vcs_info": {"vcs": "hg", "commit_id": COMMIT}})
        for recorded in (None, from_a_folder, from_another_tool, "not json", "[]", '{"vcs_info": []}'):
            with self.subTest(recorded=recorded):
                self.assertIsNone(installed_commit(recorded))


@unittest.skipUnless(shutil.which("git"), "needs git")
class CheckoutCommitTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.package = self.root / "mutant_strain"
        self.package.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def git(self, *arguments: str) -> str:
        identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.com")
        return subprocess.run(
            ["git", *identity, *arguments], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout.strip()

    def test_the_package_folder_of_a_checkout_is_at_the_commit_of_the_checkout(self) -> None:
        self.git("init", "-q")
        self.git("commit", "-q", "--allow-empty", "-m", "first")

        self.assertEqual(checkout_commit(self.package), self.git("rev-parse", "HEAD")[:7])

    def test_a_package_folder_that_is_not_in_the_root_of_a_checkout_has_none(self) -> None:
        # As when it is installed into an environment that happens to live inside some repository.
        self.git("init", "-q")
        self.git("commit", "-q", "--allow-empty", "-m", "first")
        nested = self.root / "environment" / "site-packages" / "mutant_strain"
        nested.mkdir(parents=True)

        self.assertIsNone(checkout_commit(nested))

    def test_a_checkout_without_a_commit_has_none(self) -> None:
        self.git("init", "-q")

        self.assertIsNone(checkout_commit(self.package))

    def test_a_folder_that_is_no_checkout_has_none(self) -> None:
        self.assertIsNone(checkout_commit(self.package))

    def test_what_a_git_that_fails_prints_is_not_taken_for_a_commit(self) -> None:
        # Asked without --short, rev-parse prints the name it was given before it fails; no output of a failure counts.
        (self.root / ".git").mkdir()

        def fails(command: list[str], *, check: bool, **_: object) -> subprocess.CompletedProcess[str]:
            if check:
                raise subprocess.CalledProcessError(128, command)
            return subprocess.CompletedProcess(command, 128, stdout="HEAD\n")

        with mock.patch.object(subprocess, "run", side_effect=fails):
            self.assertIsNone(checkout_commit(self.package))


class DescribeTest(unittest.TestCase):
    def describe(self, installed: str | None, checkout: str | None) -> str:
        with (
            mock.patch.object(version, "package_version", return_value="1.2.3"),
            mock.patch.object(version, "recorded_install", return_value=installed),
            mock.patch.object(version, "checkout_commit", return_value=checkout),
        ):
            return describe()

    def test_the_name_and_the_version(self) -> None:
        self.assertEqual(self.describe(None, None), "mutant_strain 1.2.3")

    def test_the_commit_of_an_install_from_git_follows_in_parentheses(self) -> None:
        recorded = json.dumps({"vcs_info": {"vcs": "git", "commit_id": COMMIT}})

        self.assertEqual(self.describe(recorded, None), "mutant_strain 1.2.3 (e18941d)")

    def test_a_checkout_names_its_own_commit(self) -> None:
        self.assertEqual(self.describe(None, "abc1234"), "mutant_strain 1.2.3 (abc1234)")


class VersionOptionTest(unittest.TestCase):
    def printed(self, *arguments: str) -> str:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), self.assertRaises(SystemExit) as exit_:
            main(arguments)
        self.assertEqual(exit_.exception.code, 0)
        return stdout.getvalue()

    def test_the_command_says_which_version_it_is(self) -> None:
        self.assertEqual(self.printed("--version"), describe() + "\n")

    def test_the_run_command_says_it_too(self) -> None:
        self.assertEqual(self.printed("run", "--version"), describe() + "\n")


if __name__ == "__main__":
    unittest.main()
