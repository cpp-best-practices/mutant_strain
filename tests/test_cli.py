import contextlib
import io
import os
import signal
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from mutant_strain.cli import build_parser, main, options_from_arguments
from mutant_strain.console import UiMode
from mutant_strain.estimate import Order
from mutant_strain.mutators import Engine
from mutant_strain.runner import RunError, RunOptions, Strategy
from mutant_strain.safety_nets import Level


class ParserTest(unittest.TestCase):
    def help_of(self, *arguments: str) -> str:
        """The help of the command `arguments` name, as one line: it is wrapped to the width of the terminal."""
        said = io.StringIO()
        with contextlib.redirect_stdout(said), self.assertRaises(SystemExit):
            build_parser().parse_args([*arguments, "--help"])
        return " ".join(said.getvalue().split())

    def test_the_help_says_what_the_tool_is_and_what_its_command_does(self) -> None:
        text = self.help_of()
        # With the spaces around it: the description is a paragraph of its own, and nothing is added to it.
        self.assertIn(" Mutation testing for CMake/CTest C++ projects. ", text)
        self.assertIn("{run} run run mutation testing", text)

    def test_the_command_is_kept_under_its_name(self) -> None:
        self.assertEqual(build_parser().parse_args(["run"]).command, "run")

    def test_a_command_is_required(self) -> None:
        said = io.StringIO()
        with contextlib.redirect_stderr(said), self.assertRaises(SystemExit) as refused:
            build_parser().parse_args([])
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("the following arguments are required: command", said.getvalue())


def parse(*argv: str) -> RunOptions:
    return options_from_arguments(build_parser().parse_args(["run", *argv]))


EVERY_OPTION = (
    "--build-dir",
    "build-mutation",
    "-R",
    "parser",
    "-E",
    "slow",
    "--since",
    "main",
    "--strategy",
    "per-test",
    "--skip-killed",
    "--order",
    "source",
    "--engine",
    "lexer",
    "--coverage",
    "gcov",
    "--ui",
    "json",
    "--safety-nets",
    "warn",
    "--threshold",
    "75.5",
    "--strict",
    "--max-per-line",
    "3",
    "--resume",
    "--all",
    "--report-dir",
    "out",
)


class RunOptionsTest(unittest.TestCase):
    def test_defaults_match_the_readme(self) -> None:
        options = parse()
        self.assertEqual(options.build_dir, Path("."))
        self.assertEqual(options.include, None)
        self.assertEqual(options.exclude, None)
        self.assertEqual(options.since, None)
        self.assertFalse(options.skip_killed)
        self.assertIs(options.strategy, Strategy.PER_MUTANT)
        self.assertIs(options.order, Order.EFFECTIVENESS)
        self.assertTrue(options.build_cache)
        self.assertIsNone(options.safety_nets)
        self.assertIsNone(options.threshold)
        self.assertFalse(options.strict)
        self.assertIsNone(options.max_per_line)
        self.assertFalse(options.resume)
        self.assertFalse(options.show_all)
        self.assertIs(options.engine, Engine.AUTO)
        self.assertIs(options.ui, UiMode.AUTO)
        self.assertEqual(options.report_dir, Path("mutant_strain-report"))

    def test_every_option(self) -> None:
        options = parse(*EVERY_OPTION)
        self.assertEqual(options.build_dir, Path("build-mutation"))
        self.assertEqual((options.include, options.exclude, options.since), ("parser", "slow", "main"))
        self.assertTrue(options.skip_killed)
        self.assertIs(options.strategy, Strategy.PER_TEST)
        self.assertIs(options.order, Order.SOURCE)
        self.assertIs(options.engine, Engine.LEXER)
        self.assertIs(options.ui, UiMode.JSON)
        self.assertIs(options.safety_nets, Level.WARN)
        self.assertEqual(options.threshold, 75.5)
        self.assertTrue(options.strict)
        self.assertEqual(options.max_per_line, 3)
        self.assertTrue(options.resume)
        self.assertTrue(options.show_all)
        self.assertEqual(options.report_dir, Path("out"))

    def test_live_dashboard(self) -> None:
        self.assertIs(parse("--ui", "live").ui, UiMode.LIVE)

    def test_every_engine_from_the_readme(self) -> None:
        for engine in Engine:
            with self.subTest(engine=engine):
                self.assertIs(parse("--engine", str(engine)).engine, engine)

    def test_tests_run_one_at_a_time_by_default(self) -> None:
        self.assertEqual(parse().jobs, 1)

    def test_jobs_runs_the_covering_tests_of_a_mutant_in_parallel(self) -> None:
        self.assertEqual(parse("-j", "4").jobs, 4)
        self.assertEqual(parse("--jobs", "2").jobs, 2)

    def test_the_help_says_what_each_scheduling_option_chooses_and_what_it_offers(self) -> None:
        said = io.StringIO()
        with mock.patch.dict(os.environ, {"COLUMNS": "200"}), contextlib.redirect_stdout(said):
            with self.assertRaises(SystemExit):
                parse("--help")
        # As one line, because the help is wrapped to the width of the terminal.
        text = " ".join(said.getvalue().split())
        for expected in (
            "--strategy {per-test,per-mutant} per-mutant (build each mutant once and run the tests that cover it "
            "until one detects it) or per-test (build each mutant again for each test, which shows every test that "
            "detects it)",
            # Without `-j`, which the help of Python 3.12 and older follows with the N as well.
            "--jobs N run up to N of the tests covering a mutant at once; not with --strategy per-test",
            "--skip-killed with --strategy per-test, skip mutants an earlier test already killed",
            "--order {effectiveness,cost,source} effectiveness (the classes whose survivors most often show a gap "
            "in the tests first, and the cheapest mutants first within a rank), cost (the cheapest mutants first: "
            "those that rebuild the fewest translation units, then those with the fastest tests) or source (by file "
            "and offset)",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)

    def test_jobs_must_be_positive(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parse("--jobs", "0")

    def test_no_build_cache(self) -> None:
        self.assertFalse(parse("--no-build-cache").build_cache)

    def test_every_strategy_from_the_readme(self) -> None:
        for strategy in Strategy:
            with self.subTest(strategy=strategy):
                self.assertIs(parse("--strategy", str(strategy)).strategy, strategy)

    def test_backends_that_do_not_exist_yet_are_rejected(self) -> None:
        for argv in (["--engine", "clang"], ["--coverage", "llvm-cov"], ["--strategy", "per-file"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    parse(*argv)


class Terminal(io.StringIO):
    """A stream that says it is a terminal, as the one a person reads the errors on is."""

    def isatty(self) -> bool:
        return True


class MainTest(unittest.TestCase):
    """What the command says and returns when the run does not end by itself, with a stand-in for the run."""

    def run_main(self, outcome: BaseException | int, stderr: io.StringIO, **environment: str) -> tuple[int, str]:
        with (
            mock.patch("mutant_strain.cli.run", side_effect=[outcome]),
            mock.patch("sys.stderr", stderr),
            mock.patch.dict(os.environ, environment, clear=True),
        ):
            return main(["run"]), stderr.getvalue()

    def test_what_the_run_returns_is_the_exit_status(self) -> None:
        self.assertEqual(self.run_main(3, io.StringIO()), (3, ""))

    def test_an_error_of_the_run_is_one_line_and_exit_status_2(self) -> None:
        errors = (
            RunError("no tests selected"),
            FileNotFoundError("no CMakeCache.txt"),
            ValueError("bad pattern"),
            subprocess.CalledProcessError(1, ["git", "status"]),
        )
        for error in errors:
            with self.subTest(error=error):
                self.assertEqual(self.run_main(error, io.StringIO()), (2, f"mutant_strain: error: {error}\n"))

    def test_on_a_terminal_the_word_error_is_bold_and_red(self) -> None:
        painted = "mutant_strain: \033[1m\033[31merror:\033[0m no tests selected\n"
        self.assertEqual(self.run_main(RunError("no tests selected"), Terminal()), (2, painted))

    def test_the_color_is_asked_for_of_the_stream_the_error_goes_to(self) -> None:
        # Only the stream being a terminal decides here: nothing in the environment asks for color or forbids it.
        with mock.patch("sys.stdout", Terminal()):
            status, said = self.run_main(RunError("no tests selected"), io.StringIO())
        self.assertEqual((status, said), (2, "mutant_strain: error: no tests selected\n"))

    def test_an_interrupted_run_says_how_to_go_on_and_exits_as_a_shell_reports_ctrl_c(self) -> None:
        self.assertEqual(
            self.run_main(KeyboardInterrupt(), io.StringIO()),
            (130, "mutant_strain: interrupted; sources restored, continue with --resume\n"),
        )

    def test_on_a_terminal_the_word_interrupted_is_bold_and_yellow(self) -> None:
        painted = "mutant_strain: \033[1m\033[33minterrupted;\033[0m sources restored, continue with --resume\n"
        self.assertEqual(self.run_main(KeyboardInterrupt(), Terminal()), (130, painted))

    def test_a_request_to_terminate_interrupts_the_run_and_only_the_run(self) -> None:
        before = signal.getsignal(signal.SIGTERM)

        def terminated(*_: object) -> int:
            handler = signal.getsignal(signal.SIGTERM)
            assert callable(handler)
            handler(signal.SIGTERM, None)
            return 0

        with mock.patch("mutant_strain.cli.run", side_effect=terminated), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(main(["run"]), 130)
        self.assertIs(signal.getsignal(signal.SIGTERM), before)


if __name__ == "__main__":
    unittest.main()
