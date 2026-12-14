import contextlib
import os
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import IO
from unittest import mock

from mutant_strain.git import parse_changed_lines, unusable

DIFF = """\
diff --git a/src/math.cpp b/src/math.cpp
index 1111111..2222222 100644
--- a/src/math.cpp
+++ b/src/math.cpp
@@ -3,0 +4,2 @@ int f()
+  a
+  b
@@ -10 +12 @@ int g()
-old
+new
@@ -20,3 +21,0 @@ int h()
-gone
diff --git a/src/new.cpp b/src/new.cpp
new file mode 100644
--- /dev/null
+++ b/src/new.cpp
@@ -0,0 +1,3 @@
+x
+y
+z
diff --git a/src/removed.cpp b/src/removed.cpp
deleted file mode 100644
--- a/src/removed.cpp
+++ /dev/null
@@ -1 +0,0 @@
-x
"""


class ParseChangedLinesTest(unittest.TestCase):
    def test_added_and_modified_lines_per_file(self) -> None:
        self.assertEqual(
            parse_changed_lines(DIFF),
            {"src/math.cpp": {4, 5, 12}, "src/new.cpp": {1, 2, 3}},
        )


@unittest.skipUnless(shutil.which("git"), "needs git")
@contextlib.contextmanager
def written_by_child_processes() -> Iterator[IO[bytes]]:
    """A file that takes what reaches this process's standard output and error while the block runs, which is where
    a child process writes unless its output is captured."""
    with tempfile.NamedTemporaryFile() as written:
        saved = [(stream, os.dup(stream)) for stream in (1, 2)]
        try:
            for stream, _ in saved:
                os.dup2(written.fileno(), stream)
            yield written
        finally:
            for stream, original in saved:
                os.dup2(original, stream)
                os.close(original)


class UnusableTest(unittest.TestCase):
    """Why git cannot answer for a folder and the commands that put it right, before any git command fails on it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        # The folder is no repository even when the temporary folder is inside one.
        ceiling = mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.root.parent)})
        ceiling.start()
        self.addCleanup(ceiling.stop)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def git(self, *arguments: str) -> None:
        identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.com")
        subprocess.run(["git", *identity, *arguments], cwd=self.root, check=True, capture_output=True)

    def test_a_folder_that_is_no_repository(self) -> None:
        self.assertEqual(
            unusable(self.root),
            (f"{self.root} is not a git repository", "git init && git add -A && git commit -m baseline"),
        )

    def test_a_repository_without_a_commit(self) -> None:
        self.git("init", "--quiet")
        self.assertEqual(
            unusable(self.root),
            (f"the git repository of {self.root} has no commit yet", "git add -A && git commit -m baseline"),
        )

    def test_a_repository_with_a_commit_is_usable(self) -> None:
        self.git("init", "--quiet")
        self.git("commit", "--quiet", "--allow-empty", "--message", "baseline")
        self.assertIsNone(unusable(self.root))

    def test_git_does_not_speak_for_itself(self) -> None:
        # Its own "fatal: not a git repository" would reach the terminal ahead of the message that says what to do.
        with written_by_child_processes() as written:
            unusable(self.root)
            self.assertEqual(Path(written.name).read_text(), "")

    def test_git_missing_from_path(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": str(self.root)}):
            self.assertEqual(unusable(self.root), ("git is not on PATH", ""))


if __name__ == "__main__":
    unittest.main()
