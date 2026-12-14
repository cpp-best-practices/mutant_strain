import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from mutant_strain.ctest import Scheduling, executables_by_test, list_tests, scheduling, scheduling_of

FIXTURE = Path(__file__).parent / "fixtures" / "sample_project"

# What `ctest --show-only=json-v1` (CMake 4.2) lists for tests with these properties set.
LISTING = {
    "tests": [
        {"name": "locked_a", "properties": [{"name": "RESOURCE_LOCK", "value": ["other", "shared_file"]}]},
        {"name": "locked_b", "properties": [{"name": "RESOURCE_LOCK", "value": ["shared_file"]}]},
        {"name": "serial", "properties": [{"name": "RUN_SERIAL", "value": True}]},
        {"name": "wide", "properties": [{"name": "PROCESSORS", "value": 3}]},
        {"name": "setup", "properties": [{"name": "FIXTURES_SETUP", "value": ["database"]}]},
        {
            "name": "uses_fixture",
            "properties": [
                {"name": "DEPENDS", "value": ["setup"]},
                {"name": "FIXTURES_REQUIRED", "value": ["database"]},
            ],
        },
        {"name": "plain", "properties": [{"name": "WORKING_DIRECTORY", "value": "/build"}]},
        {"name": "bare"},
    ]
}


class SchedulingTest(unittest.TestCase):
    """What CTest respects when it runs tests side by side, which one `ctest` process for each test cannot."""

    def setUp(self) -> None:
        self.found = scheduling_of(LISTING)

    def test_tests_that_share_a_resource_lock_do_not_run_together(self) -> None:
        self.assertFalse(self.found["locked_a"].allows(self.found["locked_b"]))
        self.assertFalse(self.found["locked_b"].allows(self.found["locked_a"]))

    def test_a_serial_test_runs_with_no_other(self) -> None:
        self.assertFalse(self.found["serial"].allows(self.found["plain"]))
        self.assertFalse(self.found["plain"].allows(self.found["serial"]))

    def test_a_test_does_not_run_beside_the_setup_of_its_fixture(self) -> None:
        # Each `ctest` process would run the setup for itself.
        self.assertFalse(self.found["uses_fixture"].allows(self.found["setup"]))

    def test_a_lock_and_a_fixture_of_the_same_name_are_different_things(self) -> None:
        locked = scheduling_of(
            {"tests": [{"name": "t", "properties": [{"name": "RESOURCE_LOCK", "value": ["database"]}]}]}
        )
        self.assertTrue(locked["t"].allows(self.found["uses_fixture"]))

    def test_tests_with_nothing_in_common_run_together(self) -> None:
        for name in ("locked_a", "wide", "uses_fixture", "bare"):
            with self.subTest(name=name):
                self.assertTrue(self.found["plain"].allows(self.found[name]))

    def test_the_processors_a_test_needs_are_read(self) -> None:
        self.assertEqual(self.found["wide"], Scheduling(processors=3))
        self.assertEqual(self.found["bare"], Scheduling())


@unittest.skipUnless(
    shutil.which("cmake") and shutil.which("ctest") and shutil.which("g++"), "needs cmake, ctest and g++"
)
class TestExecutablesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.build_dir = Path(self._tmp.name).resolve()
        subprocess.run(["cmake", "-S", str(FIXTURE), "-B", str(self.build_dir)], check=True, capture_output=True)
        subprocess.run(["cmake", "--build", str(self.build_dir)], check=True, capture_output=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_each_test_maps_to_the_program_it_runs(self) -> None:
        self.assertEqual(
            executables_by_test(self.build_dir),
            {"sample_tests": self.build_dir / "sample_tests", "other_tests": self.build_dir / "other_tests"},
        )

    def test_the_tests_are_those_that_match_the_include_pattern_and_not_the_exclude_pattern(self) -> None:
        self.assertEqual(list_tests(self.build_dir, None, None), ["sample_tests", "other_tests"])
        self.assertEqual(list_tests(self.build_dir, "^sample", None), ["sample_tests"])
        self.assertEqual(list_tests(self.build_dir, None, "^sample"), ["other_tests"])
        self.assertEqual(list_tests(self.build_dir, "_tests$", "^other"), ["sample_tests"])
        self.assertEqual(list_tests(self.build_dir, "^sample", "^sample"), [])

    def test_a_listing_that_ctest_cannot_give_is_an_error(self) -> None:
        unreadable = self.build_dir / "unreadable"
        unreadable.mkdir()
        (unreadable / "CTestTestfile.cmake").write_text('include("/no/such/file.cmake")\n')
        with self.assertRaises(subprocess.CalledProcessError):
            list_tests(unreadable, None, None)

    def test_tests_without_scheduling_properties_may_run_beside_any_other(self) -> None:
        self.assertEqual(scheduling(self.build_dir), {"sample_tests": Scheduling(), "other_tests": Scheduling()})


if __name__ == "__main__":
    unittest.main()
