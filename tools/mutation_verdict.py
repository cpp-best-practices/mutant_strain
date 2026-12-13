"""Judges what `mutmut results --all true` prints: fails when a mutant of the changed functions went undetected.

    mutmut results --all true | python tools/mutation_verdict.py patterns.txt

mutmut 3 exits with success whatever survives, so the job that runs it has to judge the results itself. A mutant
that survives is a change to the code that no test notices: kill it with a test, or, when it changes nothing a test
could observe, mark its line `# pragma: no mutate` and say why. `patterns.txt` holds the patterns that
tools/changed_mutants.py printed, which name the mutants the run was asked for.
"""

import fnmatch
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

# A line of the results: a mutant and what became of it.
RESULT = re.compile(r"^\s+(?P<name>\S+): (?P<status>.+)$")
# The mutant made a test fail, ran until mutmut stopped it, or did not pass the type checker.
DETECTED = frozenset({"killed", "timeout", "caught by type check"})
# The run ended before it came to the mutant.
NOT_REACHED = frozenset({"not checked", "check was interrupted by user"})
ADVICE = (
    "Kill each with a test. A mutant that changes nothing a test could observe is equivalent: mark its line "
    "`# pragma: no mutate` and say why in the same comment."
)


def verdicts(results: str, patterns: Sequence[str]) -> dict[str, str]:
    """What became of each mutant that one of `patterns` names, from the text of the results."""
    found: dict[str, str] = {}
    for line in results.splitlines():
        result = RESULT.match(line)
        if result is not None and any(fnmatch.fnmatchcase(result["name"], pattern) for pattern in patterns):
            found[result["name"]] = result["status"]
    return found


def undetected(verdicts: Mapping[str, str]) -> list[str]:
    """The mutants the run came to and no test noticed; a status that is not known counts, so that it gets a look."""
    return [name for name, status in verdicts.items() if status not in DETECTED | NOT_REACHED]


def judge(verdicts: Mapping[str, str]) -> tuple[int, list[str]]:
    """The exit status for the job and the lines of its report."""
    if not verdicts:
        return 0, ["The changed functions hold nothing to mutate."]
    checked = sum(status not in NOT_REACHED for status in verdicts.values())
    counted = "mutant" if len(verdicts) == 1 else "mutants"
    lines = [
        f"{checked} of {len(verdicts)} {counted} of the changed functions {'was' if len(verdicts) == 1 else 'were'} checked."
    ]
    if checked == 0:
        return 1, [*lines, "", "The run tested nothing, which is not the same as finding nothing."]
    survivors = undetected(verdicts)
    if not survivors:
        return 0, [*lines, "", "Of those, none survived."]
    listed = [f"    {name}: {verdicts[name]}" for name in survivors]
    return 1, [*lines, "", "```", *listed, "```", "", ADVICE]


def main(argv: Sequence[str], results: TextIO = sys.stdin) -> int:
    [patterns_file] = argv
    patterns = Path(patterns_file).read_text(encoding="utf-8").split()
    status, lines = judge(verdicts(results.read(), patterns))
    print("\n".join(["## Mutation testing of the changed functions", "", *lines]))
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
