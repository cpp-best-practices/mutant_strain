import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mutant_strain.ctest import (
    KILL_GRACE_SECONDS,
    RunResult,
    Scheduling,
    executables_by_test,
    list_tests,
    offline,
    run_test,
    scheduling,
    scheduling_of,
)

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


DEBUG_SERVER = {"DEBUGINFOD_URLS": "https://debuginfod.example.com"}


class OfflineTest(unittest.TestCase):
    """The environment of what a run starts: a sanitizer's symbolizer does not ask a debug server from it."""

    def test_the_variable_that_names_the_debug_servers_is_left_out(self) -> None:
        self.assertEqual(
            offline({"PATH": "/usr/bin", **DEBUG_SERVER, "HOME": "/home/me"}),
            {
                "PATH": "/usr/bin",
                "HOME": "/home/me",
            },
        )

    def test_an_environment_without_that_variable_is_the_same(self) -> None:
        self.assertEqual(offline({"PATH": "/usr/bin"}), {"PATH": "/usr/bin"})


class RunTestTest(unittest.TestCase):
    """How `run_test` starts CTest for one test, and what it makes of the result."""

    def setUp(self) -> None:
        self.ctest = self.enterContext(mock.patch("mutant_strain.ctest.subprocess.run"))
        self.ctest.return_value = subprocess.CompletedProcess([], 0, "", "")
        self.clock = self.enterContext(mock.patch("mutant_strain.ctest.time.monotonic", side_effect=[100.0, 102.5]))

    def test_ctest_runs_the_test_of_exactly_that_name_and_shows_what_it_prints(self) -> None:
        run_test(Path("/build"), "sample.tests", 2.2)
        [command] = self.ctest.call_args.args
        self.assertEqual(command, ["ctest", "--verbose", "--timeout", "3", "-R", r"^sample\.tests$"])

    def test_ctest_runs_in_the_build_folder_with_time_to_stop_a_test_that_is_too_slow(self) -> None:
        run_test(Path("/build"), "sample_tests", 2.25)
        self.assertEqual(
            self.ctest.call_args.kwargs,
            {
                "cwd": Path("/build"),
                "capture_output": True,
                "text": True,
                "errors": "replace",
                "timeout": 2.25 + KILL_GRACE_SECONDS,
                "env": offline(os.environ),
            },
        )

    def test_the_test_does_not_see_the_debug_servers_of_the_shell(self) -> None:
        with mock.patch.dict(os.environ, {**DEBUG_SERVER, "SEEN_BY_THE_TEST": "yes"}):
            run_test(Path("/build"), "sample_tests", 2.0)
        environment = self.ctest.call_args.kwargs["env"]
        self.assertNotIn("DEBUGINFOD_URLS", environment)
        self.assertEqual(environment["SEEN_BY_THE_TEST"], "yes")

    def test_the_result_is_the_exit_status_what_both_streams_had_and_the_time_it_took(self) -> None:
        self.ctest.return_value = subprocess.CompletedProcess([], 8, "printed\n", "complained\n")
        self.assertEqual(
            run_test(Path("/build"), "sample_tests", 2.0),
            RunResult(returncode=8, output="printed\ncomplained\n", duration=2.5, timed_out=False),
        )

    def test_a_test_that_ctest_stopped_at_the_timeout_timed_out(self) -> None:
        self.ctest.return_value = subprocess.CompletedProcess([], 8, "1/1 Test #1: sample_tests ...***Timeout\n", "")
        result = run_test(Path("/build"), "sample_tests", 2.0)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.returncode, 8)

    def test_a_ctest_that_had_to_be_stopped_timed_out_with_what_it_had_printed(self) -> None:
        self.ctest.side_effect = subprocess.TimeoutExpired(["ctest"], 12.0, output="so far\n")
        self.assertEqual(
            run_test(Path("/build"), "sample_tests", 2.0),
            RunResult(returncode=None, output="so far\n", duration=2.5, timed_out=True),
        )

    def test_a_ctest_that_had_to_be_stopped_before_its_output_was_text_has_none(self) -> None:
        for output in (b"so far\n", None):
            with self.subTest(output=output):
                self.clock.side_effect = [100.0, 102.5]
                self.ctest.side_effect = subprocess.TimeoutExpired(["ctest"], 12.0, output=output)
                self.assertEqual(run_test(Path("/build"), "sample_tests", 2.0).output, "")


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
