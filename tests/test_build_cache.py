import json
import tempfile
import unittest
from pathlib import Path

from mutant_strain.build_cache import CACHE_DIRECTORY, BuildFailureCache, cache_path
from mutant_strain.mutators import Mutant

BROKEN = Mutant("src/a.cpp", 3, 5, 40, "aor", "*", "/")
SAME_ID_ELSEWHERE = Mutant("src/b.cpp", 3, 5, 40, "aor", "*", "/")


class CachePathTest(unittest.TestCase):
    def test_is_named_after_the_commit_and_the_compilation_database(self) -> None:
        path = cache_path(Path("build"), "abc123", b"[]")
        self.assertEqual(path.parent, Path("build") / CACHE_DIRECTORY)
        self.assertTrue(path.name.startswith("abc123-"))

    def test_a_reconfigured_build_gets_a_different_cache(self) -> None:
        self.assertNotEqual(cache_path(Path("build"), "abc123", b"[]"), cache_path(Path("build"), "abc123", b"[{}]"))

    def test_a_new_commit_gets_a_different_cache(self) -> None:
        self.assertNotEqual(cache_path(Path("build"), "abc123", b"[]"), cache_path(Path("build"), "def456", b"[]"))


class BuildFailureCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / CACHE_DIRECTORY / "commit-fingerprint.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a_missing_file_is_an_empty_cache(self) -> None:
        cache = BuildFailureCache.load(self.path)
        self.assertEqual(len(cache), 0)
        self.assertIsNone(cache.failure(BROKEN))

    def test_failures_survive_a_reload(self) -> None:
        BuildFailureCache.load(self.path).add(BROKEN, "build failed")

        reloaded = BuildFailureCache.load(self.path)

        self.assertEqual(reloaded.failure(BROKEN), "build failed")
        self.assertIsNone(reloaded.failure(SAME_ID_ELSEWHERE))
        self.assertEqual(len(reloaded), 1)

    def test_mutants_killed_at_compile_time_survive_a_reload_apart_from_build_failures(self) -> None:
        BuildFailureCache.load(self.path).add_compile_time_kill(BROKEN, "static assertion failed")

        reloaded = BuildFailureCache.load(self.path)

        self.assertEqual(reloaded.compile_time_kill(BROKEN), "static assertion failed")
        self.assertIsNone(reloaded.failure(BROKEN))
        self.assertIsNone(reloaded.compile_time_kill(SAME_ID_ELSEWHERE))
        self.assertEqual(len(reloaded), 1)

    def test_mutants_a_warning_rejects_survive_a_reload_apart_from_build_failures(self) -> None:
        BuildFailureCache.load(self.path).add_warning_rejection(BROKEN, "rejected by -Werror=parentheses")

        reloaded = BuildFailureCache.load(self.path)

        self.assertEqual(reloaded.warning_rejection(BROKEN), "rejected by -Werror=parentheses")
        self.assertIsNone(reloaded.failure(BROKEN))
        self.assertIsNone(reloaded.compile_time_kill(BROKEN))
        self.assertIsNone(reloaded.warning_rejection(SAME_ID_ELSEWHERE))
        self.assertEqual(len(reloaded), 1)

    def test_a_cache_from_before_warnings_were_told_apart_is_an_empty_cache(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"version": 1, "build_failures": {BROKEN.key: "rejected by -fsyntax-only"}}))
        self.assertEqual(len(BuildFailureCache.load(self.path)), 0)

    def test_the_file_is_json_in_utf8_that_a_person_can_read_with_one_entry_to_a_line(self) -> None:
        cache = BuildFailureCache.load(self.path)
        cache.add(BROKEN, "‘x’ was not declared")
        cache.add_warning_rejection(SAME_ID_ELSEWHERE, "rejected by -Werror=parentheses")
        self.assertEqual(
            self.path.read_bytes().decode("utf-8"),
            "{\n"
            ' "version": 2,\n'
            ' "build_failures": {\n'
            '  "src/a.cpp:3:5:*:/": "‘x’ was not declared"\n'
            " },\n"
            ' "compile_time_kills": {},\n'
            ' "warning_rejections": {\n'
            '  "src/b.cpp:3:5:*:/": "rejected by -Werror=parentheses"\n'
            " }\n"
            "}\n",
        )
        self.assertEqual([entry.name for entry in self.path.parent.iterdir()], [self.path.name])

    def test_the_folders_above_the_file_are_made_however_many_are_missing(self) -> None:
        path = Path(self._tmp.name) / "build" / "debug" / CACHE_DIRECTORY / "commit-fingerprint.json"
        BuildFailureCache.load(path).add(BROKEN, "build failed")
        self.assertEqual(BuildFailureCache.load(path).failure(BROKEN), "build failed")

    def test_an_in_memory_cache_writes_nothing(self) -> None:
        cache = BuildFailureCache()
        cache.add(BROKEN, "build failed")
        self.assertEqual(cache.failure(BROKEN), "build failed")
        self.assertFalse(self.path.parent.exists())

    def test_a_corrupt_file_is_an_empty_cache(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{ not json")
        self.assertEqual(len(BuildFailureCache.load(self.path)), 0)

    def test_another_format_version_is_an_empty_cache(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"version": 0, "build_failures": {BROKEN.key: "build failed"}}))
        self.assertEqual(len(BuildFailureCache.load(self.path)), 0)


if __name__ == "__main__":
    unittest.main()
