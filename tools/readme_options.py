"""Writes the README's table of options from the argument parser, so that the two cannot drift apart.

    python tools/readme_options.py           # print the table
    python tools/readme_options.py --write   # put it into README.md, between the two markers

`tests/test_readme.py` fails when the table in the README is not the one this prints.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from mutant_strain.cli import build_parser

README = Path(__file__).resolve().parent.parent / "README.md"
START = "<!-- options: written by tools/readme_options.py -->\n"
END = "<!-- options: end -->\n"
HEADER = ["| Option | Default | Description |", "| --- | --- | --- |"]


def run_parser() -> argparse.ArgumentParser:
    """The parser of `mutant_strain run`, which argparse keeps among the actions of the command's own parser."""
    for action in build_parser()._actions:
        parser = action.choices.get("run") if isinstance(action.choices, dict) else None
        if isinstance(parser, argparse.ArgumentParser):
            return parser
    raise LookupError("the command line has no run command")


def _value(action: argparse.Action) -> str:
    """What follows the option on the command line: its choices, its placeholder, or nothing for a switch."""
    if action.nargs == 0:
        return ""
    if action.choices is not None:
        return " {" + ",".join(str(choice) for choice in action.choices) + "}"
    return f" {action.metavar or action.dest.upper()}"


def _default(action: argparse.Action) -> str:
    """The default worth a cell: not that of a switch, which is off, nor of an option that is simply not given."""
    if action.nargs == 0 or action.default is None:
        return ""
    return f"`{action.default}`"


def _row(action: argparse.Action) -> str:
    names = ", ".join(f"`{name}{_value(action)}`" for name in action.option_strings)
    description = (action.help or "").replace("|", "\\|")
    return f"| {names} | {_default(action)} | {description[:1].upper()}{description[1:]} |"


def options_table() -> str:
    """The table of the options of `mutant_strain run`, one row each, in the order of `--help`."""
    actions = [action for action in run_parser()._actions if not isinstance(action, argparse._HelpAction)]
    return "\n".join([*HEADER, *map(_row, actions)]) + "\n"


def table_in(text: str) -> str:
    """The table between the markers in `text`, the README."""
    return text.partition(START)[2].partition(END)[0]


def with_table(text: str, table: str) -> str:
    before, start, rest = text.partition(START)
    _, end, after = rest.partition(END)
    if not start or not end:
        raise LookupError(f"README.md needs the lines {START.strip()!r} and {END.strip()!r} around the table")
    return before + start + table + end + after


def main(argv: Sequence[str]) -> int:
    if list(argv) == ["--write"]:
        README.write_text(with_table(README.read_text(encoding="utf-8"), options_table()), encoding="utf-8")
        return 0
    sys.stdout.write(options_table())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
