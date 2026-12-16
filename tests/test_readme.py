"""The README against the code: what it lists is what the code has, so the two cannot drift apart again."""

import importlib.util
import re
import tomllib
import unittest
from pathlib import Path
from types import ModuleType

from mutant_strain.config import DEFAULT_ASSERTIONS, KNOWN_KEYS
from mutant_strain.replacements import EFFECTIVENESS, NEGATIONS, OPERATOR_CLASSES, REPLACEMENTS, STATEMENT_CLASSES
from mutant_strain.results import SCORED_STATES, MutantState
from mutant_strain.safety_nets import DEFAULT_LEVELS, SafetyNet

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
TOOL = ROOT / "tools" / "readme_options.py"
# The first cell of a row of a table, when it is all code: `killed` in "| `killed` | A test failed | Yes |".
FIRST_CELL = re.compile(r"(?m)^\| `([^`|]+)` \|")


def load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("readme_options", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def readme() -> str:
    return README.read_text(encoding="utf-8")


def section(title: str) -> str:
    """The text of the README's section `title`, up to the next heading of the same or a higher level."""
    level = len(title.partition(" ")[0])
    inside: list[str] | None = None
    fenced = False
    for line in readme().splitlines():
        fenced ^= line.startswith("```")
        heading = not fenced and line.startswith("#")
        if line == title:
            inside = []
        elif inside is not None and heading and len(line.partition(" ")[0]) <= level:
            break
        elif inside is not None:
            inside.append(line)
    assert inside is not None, f"the README has no section {title!r}"
    return "\n".join(inside)


def rows(text: str) -> dict[str, list[str]]:
    """The rows of the tables in `text` whose first cell is code, by that cell, with their other cells."""
    found: dict[str, list[str]] = {}
    for line in text.splitlines():
        first = FIRST_CELL.match(line)
        if first is not None:
            found[first.group(1)] = [cell.strip() for cell in line.strip().strip("|").split("|")[1:]]
    return found


class OptionsTest(unittest.TestCase):
    def test_the_table_of_options_is_the_one_the_argument_parser_gives(self) -> None:
        tool = load_tool()

        self.assertEqual(tool.table_in(readme()), tool.options_table(), "run `python tools/readme_options.py --write`")

    def test_every_option_of_the_run_command_has_a_row(self) -> None:
        table = load_tool().options_table()
        for option in ("--build-dir", "-R", "-E", "--jobs", "--order", "--compile-time", "--report-dir", "--version"):
            with self.subTest(option=option):
                self.assertRegex(table, rf"(?m)^\| `[^|]*{re.escape(option)}\b")


class ResultStatesTest(unittest.TestCase):
    def test_the_table_lists_the_states_a_mutant_can_have(self) -> None:
        self.assertEqual(list(rows(section("## Result states"))), [state.value for state in MutantState])

    def test_it_says_which_states_count_toward_the_score(self) -> None:
        for state, cells in rows(section("## Result states")).items():
            with self.subTest(state=state):
                self.assertEqual(cells[-1].startswith("Yes"), MutantState(state) in SCORED_STATES)


class WhatIsMutatedTest(unittest.TestCase):
    def test_the_table_lists_every_operator_under_its_class(self) -> None:
        listed: dict[str, set[str]] = {}
        for line in section("### What is mutated").splitlines():
            cells = line.replace("\\|", "\N{BROKEN BAR}").split("|")
            first = FIRST_CELL.match(line)
            if first is not None and first.group(1) in OPERATOR_CLASSES and first.group(1) not in STATEMENT_CLASSES:
                operators = re.findall(r"`([^`]+)`", cells[2].replace("\N{BROKEN BAR}", "|"))
                listed.setdefault(first.group(1), set()).update(operators)
        expected: dict[str, set[str]] = {}
        for operator, (operator_class, _) in (*REPLACEMENTS.items(), *NEGATIONS.items()):
            expected.setdefault(operator_class, set()).add(operator)

        self.assertEqual(listed, expected)

    def test_the_table_of_statements_lists_their_classes(self) -> None:
        listed = [
            first.group(1)
            for first in map(FIRST_CELL.match, section("### What is mutated").splitlines())
            if first is not None and first.group(1) in STATEMENT_CLASSES
        ]

        self.assertEqual(tuple(dict.fromkeys(listed)), STATEMENT_CLASSES)

    def test_the_classes_it_names_for_the_operators_key_are_the_ones_there_are(self) -> None:
        [paragraph] = [text for text in section("## Configuration").split("\n\n") if text.startswith("`operators`")]

        self.assertEqual(tuple(re.findall(r"`([a-z]{3})`", paragraph)), OPERATOR_CLASSES)


class WhyEachClassTest(unittest.TestCase):
    def test_it_lists_the_classes_by_their_rank(self) -> None:
        ranks = re.findall(r"^\d+\. \*\*(.+?)\*\*", section("### Why each class"), re.MULTILINE)

        self.assertEqual(tuple(tuple(re.findall(r"`([a-z]{3})`", rank)) for rank in ranks), EFFECTIVENESS)


class SafetyNetsTest(unittest.TestCase):
    def test_the_table_lists_every_safety_net_with_its_default_level(self) -> None:
        listed = {net: cells[-1].strip("`") for net, cells in rows(section("## Safety nets")).items()}

        self.assertEqual(listed, {net.value: DEFAULT_LEVELS[net].value for net in SafetyNet})


class ConfigurationTest(unittest.TestCase):
    def test_the_example_uses_every_key_the_file_can_hold_and_no_other(self) -> None:
        example = re.search(r"(?s)```toml\n(.*?)```", section("## Configuration"))
        assert example is not None

        self.assertEqual(set(tomllib.loads(example.group(1))), KNOWN_KEYS)

    def test_the_assertion_patterns_it_lists_are_the_ones_used_without_the_key(self) -> None:
        [paragraph] = [text for text in section("## Configuration").split("\n\n") if text.startswith("`assertions`")]
        listed = paragraph.partition("these\npatterns are used: ")[2].partition(". The key replaces them")[0]

        self.assertEqual(tuple(re.findall(r"`([^`]+)`", listed)), DEFAULT_ASSERTIONS)


class WholeReadmeTest(unittest.TestCase):
    def test_nothing_is_left_to_fill_in(self) -> None:
        self.assertNotIn("TODO", readme())
        self.assertNotIn("design stage", readme())

    def test_the_license_is_the_one_the_package_declares(self) -> None:
        declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(declared["license"], "Unlicense")
        self.assertIn("[The Unlicense](LICENSE.txt)", section("## License"))
        for file in declared["license-files"]:
            self.assertTrue((ROOT / file).is_file())

    def test_the_python_it_asks_for_is_the_one_the_package_asks_for(self) -> None:
        declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        minimum = declared["requires-python"].removeprefix(">=")

        self.assertIn(f"- Python {minimum}+", section("## Requirements"))


if __name__ == "__main__":
    unittest.main()
