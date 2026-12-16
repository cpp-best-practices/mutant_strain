"""The command line."""

import argparse
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from types import FrameType

from . import NAME
from .config import CONFIG_FILE
from .console import BOLD, RED, YELLOW, UiMode, paint, wants_color
from .estimate import Order
from .mutators import Engine
from .runner import REPORT_DIRECTORY, RunError, RunOptions, Strategy, run
from .safety_nets import Level
from .version import describe


SKIP_KILLED_HELP = (
    "with --strategy per-test, skip mutants an earlier test already killed; a test that was not given every mutant "
    "then has no score of its own"
)


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def _add_selection_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--build-dir", type=Path, default=Path("."), help="CMake build folder")
    parser.add_argument("-R", dest="include", metavar="REGEX", help="include tests by regex, as in ctest")
    parser.add_argument("-E", dest="exclude", metavar="REGEX", help="exclude tests by regex, as in ctest")
    parser.add_argument("--since", metavar="REF", help="mutate only lines changed since a git ref")


STRATEGY_HELP = (
    "per-mutant (build each mutant once and run the tests that cover it until one detects it) or per-test "
    "(build each mutant again for each test, which shows every test that detects it)"
)


def _add_scheduling_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--strategy",
        type=Strategy,
        choices=list(Strategy),
        default=Strategy.PER_MUTANT,
        help=STRATEGY_HELP,
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=_positive_int,
        default=1,
        metavar="N",
        help="run up to N of the tests covering a mutant at once; not with --strategy per-test",
    )
    parser.add_argument("--skip-killed", action="store_true", help=SKIP_KILLED_HELP)
    parser.add_argument(
        "--order",
        type=Order,
        choices=list(Order),
        default=Order.EFFECTIVENESS,
        help="effectiveness (the classes whose survivors most often show a gap in the tests first, and the cheapest "
        "mutants first within a rank), cost (the cheapest mutants first: those that rebuild the fewest translation "
        "units, then those with the fastest tests) or source (by file and offset)",
    )


def _add_mutant_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--compile-time",
        action="store_true",
        help=(
            "also mutate constexpr and consteval code no test executes, in every file a test program is compiled "
            "from; a failed static_assert kills the mutant"
        ),
    )
    parser.add_argument(
        "--no-build-cache",
        dest="build_cache",
        action="store_false",
        help="forget mutants earlier runs at this commit found to break the build, and do not remember new ones",
    )


def _add_backend_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--engine",
        type=Engine,
        choices=list(Engine),
        default=Engine.AUTO,
        help="mutation engine: auto (tree-sitter when it is installed, the lexer otherwise), cppcheck, tree-sitter or lexer",
    )
    parser.add_argument(
        "--coverage",
        choices=["auto", "gcov"],
        default="auto",
        help="coverage backend: gcov, which is also what auto picks; a Clang build needs a gcov that runs llvm-cov gcov",
    )
    parser.add_argument(
        "--ui",
        type=UiMode,
        choices=list(UiMode),
        default=UiMode.AUTO,
        help=(
            "console output: auto (live progress and color on a terminal), "
            f"live (full-screen TUI; needs {NAME}[ui]), log (plain lines) or json (events)"
        ),
    )


def _add_policy_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--safety-nets",
        type=Level,
        choices=list(Level),
        help=f"one level for every safety net, in place of its default and of what {CONFIG_FILE} says",
    )
    parser.add_argument("--threshold", type=float, metavar="PERCENT", help="exit non-zero below this score")
    parser.add_argument("--strict", action="store_true", help="abort if any test is excluded")
    parser.add_argument(
        "--max-per-line",
        type=_positive_int,
        metavar="N",
        help="cap mutants per source line, keeping those of the most effective classes",
    )
    parser.add_argument("--resume", action="store_true", help="continue an interrupted run")


def _add_report_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--all", dest="show_all", action="store_true", help="show every survivor, not just the top actions"
    )
    parser.add_argument("--report-dir", type=Path, default=Path(REPORT_DIRECTORY), help="where reports are written")


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    _add_selection_arguments(parser)
    _add_scheduling_arguments(parser)
    _add_mutant_arguments(parser)
    _add_backend_arguments(parser)
    _add_policy_arguments(parser)
    _add_report_arguments(parser)


class _ShowVersion(argparse.Action):
    """Prints the version and stops, working it out only when asked: the commit takes a call to git."""

    def __call__(self, parser: argparse.ArgumentParser, *_: object) -> None:
        print(describe())
        parser.exit()


def _add_version_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--version", action=_ShowVersion, nargs=0, help="show the version, and the commit of a copy from git"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=NAME, description="Mutation testing for CMake/CTest C++ projects.")
    _add_version_argument(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="run mutation testing")
    _add_version_argument(run_parser)
    _add_run_arguments(run_parser)
    return parser


def options_from_arguments(arguments: argparse.Namespace) -> RunOptions:
    return RunOptions(
        build_dir=arguments.build_dir,
        include=arguments.include,
        exclude=arguments.exclude,
        since=arguments.since,
        skip_killed=arguments.skip_killed,
        strategy=arguments.strategy,
        order=arguments.order,
        build_cache=arguments.build_cache,
        compile_time=arguments.compile_time,
        engine=arguments.engine,
        safety_nets=arguments.safety_nets,
        threshold=arguments.threshold,
        strict=arguments.strict,
        max_per_line=arguments.max_per_line,
        resume=arguments.resume,
        show_all=arguments.show_all,
        ui=arguments.ui,
        report_dir=arguments.report_dir,
        jobs=arguments.jobs,
    )


def _interrupt_on_terminate(signal_number: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def main(argv: Sequence[str] | None = None) -> int:
    options = options_from_arguments(build_parser().parse_args(argv))
    previous_handler = signal.signal(signal.SIGTERM, _interrupt_on_terminate)
    try:
        return run(options, sys.stdout, sys.stderr)
    except (RunError, FileNotFoundError, ValueError, subprocess.CalledProcessError) as error:
        print(f"{NAME}: {paint('error:', BOLD + RED, wants_color(sys.stderr))} {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        interrupted = paint("interrupted;", BOLD + YELLOW, wants_color(sys.stderr))
        print(f"{NAME}: {interrupted} sources restored, continue with --resume", file=sys.stderr)
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
