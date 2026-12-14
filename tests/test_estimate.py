import random
import unittest

from mutant_strain.estimate import BuildTimes, Eta, build_load, format_eta

# The ETA after 10% of the mutants must be within this fraction of the time the rest really take.
ETA_TOLERANCE = 0.25
BUILD_SECONDS = {"src/lexer.cpp": 2.0, "src/parser.cpp": 5.0, "src/codegen.cpp": 9.0}
SURVIVOR_SHARE = 0.3


class SimulatedMutant:
    """A mutant of a simulated run: its covering tests' baselines, and what building and testing it really take."""

    def __init__(self, generator: random.Random) -> None:
        self.file = generator.choice(sorted(BUILD_SECONDS))
        self.test_seconds = sum(generator.uniform(0.1, 30.0) for _ in range(generator.randint(1, 6)))
        self.build = BUILD_SECONDS[self.file] * generator.uniform(0.9, 1.1)
        # A survivor runs every covering test; a killed mutant stops early, at a test somewhere along the way.
        survives = generator.random() < SURVIVOR_SHARE
        self.testing = self.test_seconds * (generator.uniform(0.95, 1.05) if survives else generator.uniform(0.1, 0.8))


class BuildTimesTest(unittest.TestCase):
    def test_a_file_takes_the_average_of_its_builds(self) -> None:
        times = BuildTimes()
        times.observe("a.cpp", 2.0)
        times.observe("a.cpp", 4.0)
        self.assertEqual(times.estimate("a.cpp"), 3.0)

    def test_a_file_never_built_takes_as_long_as_the_average_file(self) -> None:
        times = BuildTimes()
        self.assertEqual(times.estimate("a.cpp"), 0.0)
        times.observe("a.cpp", 2.0)
        times.observe("a.cpp", 2.0)
        times.observe("b.cpp", 6.0)
        self.assertEqual(times.estimate("c.cpp"), 4.0)

    def test_a_build_takes_in_proportion_to_its_load(self) -> None:
        times = BuildTimes(jobs=2)
        # Two translation units with two jobs are a load of one and a half, and five are a load of three.
        times.observe("a.hpp", 3.0, units=2)
        self.assertEqual(times.estimate("a.hpp", units=2), 3.0)
        self.assertEqual(times.estimate("a.hpp", units=5), 6.0)

    def test_a_file_never_built_takes_what_its_load_takes_in_the_average_file(self) -> None:
        times = BuildTimes()
        times.observe("a.cpp", 2.0)
        times.observe("b.cpp", 4.0)
        self.assertEqual(times.estimate("everywhere.hpp", units=5), 15.0)

    def test_before_any_build_the_mutants_that_compile_least_cost_least_and_then_those_with_the_fastest_tests(
        self,
    ) -> None:
        times = BuildTimes()
        source_with_slow_tests = times.cost("a.cpp", 1, test_seconds=60.0)
        source_with_fast_tests = times.cost("b.cpp", 1, test_seconds=0.1)
        header_with_fast_tests = times.cost("everywhere.hpp", 5, test_seconds=0.1)
        self.assertLess(source_with_fast_tests, source_with_slow_tests)
        self.assertLess(source_with_slow_tests, header_with_fast_tests)

    def test_once_a_build_is_timed_the_cost_is_the_seconds_of_the_build_and_of_the_tests(self) -> None:
        times = BuildTimes()
        times.observe("a.cpp", 2.0)
        source_with_slow_tests = times.cost("a.cpp", 1, test_seconds=60.0)
        header_with_fast_tests = times.cost("everywhere.hpp", 5, test_seconds=0.1)
        self.assertLess(header_with_fast_tests, source_with_slow_tests)
        self.assertEqual(header_with_fast_tests, times.cost("b.cpp", 1, test_seconds=8.1))

    def test_building_costs_its_load_before_any_build_is_timed_and_its_seconds_after(self) -> None:
        times = BuildTimes(jobs=4)
        self.assertEqual(times.build_cost("everywhere.hpp", 5), 2.0)
        times.observe("a.cpp", 3.0)
        self.assertEqual(times.build_cost("everywhere.hpp", 5), 6.0)
        self.assertEqual(times.build_cost("a.cpp", 1), 3.0)


class BuildLoadTest(unittest.TestCase):
    """What a mutant costs to compile, counted in translation units that compile one after another."""

    def test_a_file_compiled_into_one_translation_unit_is_a_load_of_one(self) -> None:
        self.assertEqual(build_load(1, jobs=8), 1.0)

    def test_a_file_the_build_recorded_nothing_about_is_a_load_of_one(self) -> None:
        self.assertEqual(build_load(0, jobs=8), 1.0)

    def test_every_further_translation_unit_adds_its_share_of_the_jobs_that_compile_at_once(self) -> None:
        self.assertEqual(build_load(9, jobs=8), 2.0)
        self.assertEqual(build_load(17, jobs=8), 3.0)
        self.assertEqual(build_load(3, jobs=1), 3.0)

    def test_a_build_always_has_one_job(self) -> None:
        self.assertEqual(build_load(3, jobs=0), 3.0)


class EtaTest(unittest.TestCase):
    def test_no_estimate_before_the_first_mutant(self) -> None:
        self.assertIsNone(Eta([1.0, 2.0], ["a.cpp", "a.cpp"], BuildTimes()).remaining())

    def test_the_remaining_tests_run_at_the_pace_measured_so_far_and_builds_take_what_they_took(self) -> None:
        builds = BuildTimes()
        eta = Eta([2.0, 4.0, 6.0], ["a.cpp", "a.cpp", "b.cpp"], builds)
        builds.observe("a.cpp", 3.0)
        # The test of the first mutant took a quarter of its baseline: the rest take a quarter of theirs, plus a 3s
        # build each.
        eta.finish(0, 3.5, build_seconds=3.0)
        self.assertEqual(eta.pace(), 0.25)
        self.assertEqual(eta.remaining(), 3.0 + 1.0 + 3.0 + 1.5)

    def test_the_builds_that_remain_take_in_proportion_to_the_translation_units_they_compile(self) -> None:
        builds = BuildTimes(jobs=2)
        eta = Eta([0.0, 0.0, 0.0, 0.0], ["a.cpp", "a.hpp", "b.hpp", "a.cpp"], builds, units=[1, 3, 5, 1])
        builds.observe("a.cpp", 2.0)
        eta.finish(0, 2.0, build_seconds=2.0)
        # A translation unit builds in 2s: three of them, two at a time, in 4s, and five in 6s.
        self.assertEqual(eta.remaining(), 4.0 + 6.0 + 2.0)
        builds.observe("a.hpp", 5.0, units=3)
        eta.finish(1, 5.0, build_seconds=5.0)
        # In a.cpp a load of one takes 2s and in a.hpp it takes 2.5s: b.hpp, never built, is taken for the average,
        # and the other mutant of a.cpp for what a.cpp took.
        self.assertEqual(eta.remaining(), 3 * 2.25 + 2.0)

    def test_a_mutant_finished_twice_counts_once(self) -> None:
        eta = Eta([2.0, 2.0], ["a.cpp", "a.cpp"], BuildTimes())
        eta.finish(0, 1.0)
        eta.finish(0, 1.0)
        self.assertEqual(eta.remaining(), 1.0)
        eta.finish(1, 1.0)
        self.assertEqual(eta.remaining(), 0.0)

    def test_eta_after_a_tenth_of_the_mutants_is_close_to_the_real_remaining_time(self) -> None:
        generator = random.Random(42)  # noqa: S311 - a reproducible simulation, not a secret
        mutants = sorted((SimulatedMutant(generator) for _ in range(1000)), key=lambda mutant: mutant.test_seconds)
        builds = BuildTimes()
        eta = Eta([mutant.test_seconds for mutant in mutants], [mutant.file for mutant in mutants], builds)
        tenth = len(mutants) // 10
        for index, mutant in enumerate(mutants[:tenth]):
            builds.observe(mutant.file, mutant.build)
            eta.finish(index, mutant.build + mutant.testing, build_seconds=mutant.build)
        actual = sum(mutant.build + mutant.testing for mutant in mutants[tenth:])
        estimate = eta.remaining()
        assert estimate is not None
        self.assertLess(abs(estimate - actual) / actual, ETA_TOLERANCE, f"ETA {estimate:.0f}s, really {actual:.0f}s")


class FormatEtaTest(unittest.TestCase):
    def test_hours_minutes_and_seconds(self) -> None:
        self.assertEqual(format_eta(12.4), "12s")
        self.assertEqual(format_eta(245), "4m05s")
        self.assertEqual(format_eta(2 * 3600 + 10 * 60 + 20), "2h10m")
        self.assertEqual(format_eta(3599.6), "1h00m")


if __name__ == "__main__":
    unittest.main()
