"""What each mutant is expected to cost, and how long the mutants not yet evaluated will take.

A mutant costs the baseline durations of the tests that cover it, an upper bound since detection stops early, plus
the incremental build of its file. What the build takes is learned from the builds of that file so far, and before
the first one from its load: the translation units that the mutant compiles again.
"""

import enum
from collections import Counter, defaultdict
from collections.abc import Sequence


class Order(enum.StrEnum):
    """effectiveness runs the classes whose survivors most often show a gap in the tests first, and the cheapest
    mutants first within a rank; cost runs the cheapest mutants first; source keeps the order of files and offsets,
    for reproducibility."""

    EFFECTIVENESS = "effectiveness"
    COST = "cost"
    SOURCE = "source"


def build_load(units: int, jobs: int) -> float:
    """What a mutant costs to compile, counted in translation units that compile one after another.

    `units` is how many translation units the mutant compiles again, and `jobs` how many of them the build compiles
    at once: the first unit counts in full, and each further one for its share of the jobs. A file that the build
    recorded nothing about is taken to be compiled once.
    """
    return 1.0 + max(0, units - 1) / max(1, jobs)


class BuildTimes:
    """How long a mutant of each file takes to build, from the builds of mutants of that file so far.

    A build takes in proportion to its load: `build_load` of the translation units it compiles, with the `jobs` of
    the build. A file with no build yet is expected to take what its load takes in the average file, or nothing
    before any build.
    """

    def __init__(self, jobs: int = 1) -> None:
        self.jobs = jobs
        # For each file, the seconds and the loads of its builds, each summed.
        self._builds: dict[str, tuple[float, float]] = {}

    def load(self, units: int) -> float:
        return build_load(units, self.jobs)

    def observe(self, file: str, seconds: float, units: int = 1) -> None:
        spent, loads = self._builds.get(file, (0.0, 0.0))
        self._builds[file] = (spent + seconds, loads + self.load(units))

    def seconds_for(self, file: str, load: float) -> float:
        """What builds of `file` that add up to `load` take."""
        if file in self._builds:
            spent, loads = self._builds[file]
            return load * spent / loads
        rates = [spent / loads for spent, loads in self._builds.values()]
        return load * sum(rates) / len(rates) if rates else 0.0

    def estimate(self, file: str, units: int = 1) -> float:
        return self.seconds_for(file, self.load(units))

    def build_cost(self, file: str, units: int) -> float:
        """What sorts the mutants that build fastest first: seconds once a build has been timed, the load before."""
        return self.estimate(file, units) if self._builds else self.load(units)

    def cost(self, file: str, units: int, test_seconds: float) -> tuple[float, ...]:
        """What sorts the mutants with the cheapest first: seconds, once a build has been timed.

        Before that nobody knows what a translation unit costs against a second of testing. Then the mutants that
        compile least come first, and among those the ones with the fastest tests.
        """
        building = self.build_cost(file, units)
        return (building + test_seconds,) if self._builds else (building, test_seconds)


class Eta:
    """The time the mutants not yet evaluated will take.

    Their builds take what builds of their files took so far, for the translation units that each of them compiles:
    `units`, or one each.

    `tests` holds, for each mutant, the baseline durations of the tests that cover it, in the order they run. They
    stop at the first test that detects the mutant, so a later test of a mutant is expected only as often as, so
    far, the tests at each place before it were followed by the next. The tests that are expected run at the pace
    of those that ran. All of it is measured, so the estimate improves as results arrive.

    Sums are kept per file and per place in the order of the tests, so each update is cheap even with many thousands
    of mutants.
    """

    def __init__(
        self,
        tests: Sequence[Sequence[float]],
        files: Sequence[str],
        build_times: BuildTimes,
        units: Sequence[int] | None = None,
    ) -> None:
        self.tests = [tuple(each) for each in tests]
        self.files = list(files)
        self.build_times = build_times
        self.loads = [build_times.load(each) for each in units or [1] * len(self.files)]
        self.finished: set[int] = set()
        # What the tests that ran took, and what the same tests took at their baselines.
        self.spent_testing = 0.0
        self.ran_test_seconds = 0.0
        self.mutants_tested = 0
        # For each place in the order of the tests, the tests that ran there with another one after them, and how
        # many of them that one followed.
        self.followable: Counter[int] = Counter()
        self.followed: Counter[int] = Counter()
        # For each place, the baselines of the tests that the unfinished mutants have there. A mutant has a test at
        # a place only if it has one at each place before it, so the places are in their order.
        self.remaining_tests: defaultdict[int, float] = defaultdict(float)
        # For each file, the loads of the builds of its mutants that are not finished, summed.
        self.remaining_loads: dict[str, float] = {}
        for file, load, covering in zip(self.files, self.loads, self.tests):
            self.remaining_loads[file] = self.remaining_loads.get(file, 0.0) + load
            for place, seconds in enumerate(covering):
                self.remaining_tests[place] += seconds

    def finish(self, index: int, seconds: float, build_seconds: float = 0.0, tests_run: int = 0) -> None:
        """Records that mutant `index` took `seconds`, `build_seconds` of them building; it counts once.

        `tests_run` of its tests ran: the first ones.
        """
        if index in self.finished:
            return
        self.finished.add(index)
        self.spent_testing += max(0.0, seconds - build_seconds)
        self.ran_test_seconds += sum(self.tests[index][:tests_run])
        self.mutants_tested += tests_run > 0
        self.remaining_loads[self.files[index]] -= self.loads[index]
        for place, baseline in enumerate(self.tests[index]):
            self.remaining_tests[place] -= baseline
        for place in range(min(tests_run, len(self.tests[index]) - 1)):
            self.followable[place] += 1
            self.followed[place] += place + 1 < tests_run

    def pace(self) -> float:
        """Seconds of testing per second of baseline of the tests that ran; 1 until a test with a baseline has run."""
        return self.spent_testing / self.ran_test_seconds if self.ran_test_seconds > 0.0 else 1.0

    def goes_on(self, place: int) -> float:
        """The share of the tests at `place` in the order that the next test of their mutant followed.

        One test of either kind is counted before the first, so a few results do not settle it.
        """
        return (self.followed[place] + 1) / (self.followable[place] + 2)

    def reached(self) -> float:
        """The share of the mutants that ran a test at all: the others did not build, or their outcome was known.

        One mutant that ran a test is counted before the first.
        """
        return (self.mutants_tested + 1) / (len(self.finished) + 1)

    def remaining(self) -> float | None:
        """Seconds until every mutant is evaluated, or None before the first one is."""
        if not self.finished:
            return None
        builds = sum(self.build_times.seconds_for(file, max(0.0, load)) for file, load in self.remaining_loads.items())
        chance, expected = self.reached(), 0.0
        for place, seconds in self.remaining_tests.items():
            expected += max(0.0, seconds) * chance
            chance *= self.goes_on(place)
        return builds + expected * self.pace()


def format_eta(seconds: float) -> str:
    """`2h10m`, `4m05s` or `12s`: short enough for the end of a log line."""
    whole = round(seconds)
    if whole >= 3600:
        hours, minutes = divmod(round(seconds / 60), 60)
        return f"{hours}h{minutes:02}m"
    minutes, rest = divmod(whole, 60)
    return f"{minutes}m{rest:02}s" if minutes else f"{rest}s"
