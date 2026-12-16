"""Console summaries, action items, `report.json` and `events.jsonl`."""

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Self, TextIO

from . import NAME
from .mutators import Mutant, skips_a_statement
from .config import CONFIG_FILE
from .console import plural
from .patterns import find_assertions, pattern_lines, patterns_json
from .statements import RETURN_VALUES, STATEMENT_DELETION
from .results import (
    DETECTED_STATES,
    CombinedResult,
    MutantResult,
    MutantState,
    SurvivorKind,
    SCORED_STATES,
    mutation_score,
)

MUTATION_TESTING_ELEMENTS_STATUS = {
    MutantState.KILLED: "Killed",
    MutantState.KILLED_BY_SANITIZER: "Killed",
    MutantState.KILLED_AT_COMPILE_TIME: "Killed",
    MutantState.TIMEOUT: "Timeout",
    MutantState.SURVIVED: "Survived",
    MutantState.SKIPPED_UNEVALUATED: "Ignored",
    MutantState.COMPILE_ERROR: "CompileError",
    MutantState.REJECTED_BY_WARNING: "CompileError",
    MutantState.IGNORED: "Ignored",
}
NOT_REACHED_HINT = "add a test input that takes the other branch"
TAB_WIDTH = 4
EXCERPT_GUTTER = 5


def format_score(score: float | None) -> str:
    return "n/a" if score is None else f"{score * 100:.1f}%"


def _own_score(states: Sequence[MutantState], spared: int) -> str:
    """The score of one test; it has none when it was not given the mutants an earlier test had killed."""
    if spared:
        return f"n/a ({spared} skipped: killed by an earlier test)"
    return format_score(mutation_score(states))


def summary_line(test: str, results: Sequence[MutantResult], width: int, spared: int = 0) -> str:
    """How `test` fared against the mutants it ran on; `spared` counts those it was not given."""
    states = [result.state for result in results]
    return (
        f"{test:<{width}}   score {_own_score(states, spared)}"
        f"   killed {states.count(MutantState.KILLED)}"
        f"  sanitizer {states.count(MutantState.KILLED_BY_SANITIZER)}"
        f"  timeout {states.count(MutantState.TIMEOUT)}"
        f"  survived {states.count(MutantState.SURVIVED)}"
    )


def _change(entry: CombinedResult) -> str:
    return f"`{entry.mutant.original}` → `{entry.mutant.replacement}`"


def _survivor_label(entry: CombinedResult) -> str:
    """` (not_detected, in MY_ASSERT)`: the kind of survivor, and the assertion macro whose call it lies in."""
    notes = [
        *([] if entry.survivor is None else [str(entry.survivor)]),
        *([] if entry.assertion is None else [f"in {entry.assertion}"]),
    ]
    return f" ({', '.join(notes)})" if notes else ""


def compiler_warning(entry: CombinedResult, source_root: Path) -> str:
    mutant = entry.mutant
    return (
        f"{source_root / mutant.file}:{mutant.line}:{mutant.column}: warning: "
        f"{entry.state} [{mutant.operator}] {_change(entry)}{_survivor_label(entry)}"
    )


def source_excerpt(mutant: Mutant, source: str) -> list[str]:
    """The mutated line with a caret under the operator and the replacement below it, as GCC shows a fix-it."""
    lines = source.splitlines()
    if not 1 <= mutant.line <= len(lines):
        return []
    text = lines[mutant.line - 1]
    indent = " " * len(text[: mutant.column - 1].expandtabs(TAB_WIDTH))
    gutter = " " * EXCERPT_GUTTER
    return [
        f"{mutant.line:>{EXCERPT_GUTTER}} | {text.expandtabs(TAB_WIDTH)}",
        f"{gutter} | {indent}^{'~' * (len(mutant.original) - 1)}",
        f"{gutter} | {indent}{mutant.replacement}",
    ]


@dataclass(frozen=True, slots=True)
class FileScore:
    file: str
    mutants: int
    detected: int
    survived: int

    @property
    def score(self) -> float | None:
        scored = self.detected + self.survived
        return None if scored == 0 else self.detected / scored


def file_scores(combined: Iterable[CombinedResult]) -> list[FileScore]:
    by_file: dict[str, list[MutantState]] = {}
    for entry in combined:
        by_file.setdefault(entry.mutant.file, []).append(entry.state)
    return [
        FileScore(
            file=file,
            mutants=len(states),
            detected=sum(state in DETECTED_STATES for state in states),
            survived=states.count(MutantState.SURVIVED),
        )
        for file, states in sorted(by_file.items())
    ]


def hint(entry: CombinedResult) -> str:
    if entry.assertion is not None:
        return f"test that `{entry.assertion}` fails, or name it under `arid` in {CONFIG_FILE}"
    if entry.survivor is SurvivorKind.NOT_REACHED:
        return NOT_REACHED_HINT
    change = (entry.mutant.operator, entry.mutant.original)
    if entry.mutant.operator == "aor" or change == ("uod", "-"):
        return "assert the computed value"
    if entry.mutant.operator in ("asr", "bsr", "uor"):
        return "assert the updated value"
    if entry.mutant.operator == "uod":
        return "assert what the negated value decides"
    if entry.mutant.operator == RETURN_VALUES:
        return "assert what the function returns"
    if skips_a_statement(entry.mutant):
        return "assert what the statement does: a test passes without it"
    if entry.mutant.operator == STATEMENT_DELETION:
        return "assert what the function does: a test passes when it does nothing"
    return f"add a test where `{entry.mutant.original}` and `{entry.mutant.replacement}` give different results"


def _short_function_name(function: str) -> str:
    return f"{function.partition('(')[0]}()"


# How many mutants must survive in a function, with none detected, before it is called pseudo-tested. One is one
# operator that no test tells from another: a test that expects `true` of `a && b` passes with `||` as well, and
# still checks the result.
PSEUDO_TESTED_SURVIVORS = 2


def _by_function(scored: Sequence[CombinedResult]) -> dict[str, list[CombinedResult]]:
    """The scored mutants of each function that is known by name."""
    by_function: dict[str, list[CombinedResult]] = {}
    for entry in scored:
        if entry.function is not None:
            by_function.setdefault(entry.function, []).append(entry)
    return by_function


def _is_pseudo_tested(entries: Sequence[CombinedResult]) -> bool:
    survive = all(entry.state is MutantState.SURVIVED for entry in entries)
    return survive and len(entries) >= PSEUDO_TESTED_SURVIVORS


def _alone_in_its_function(entry: CombinedResult, by_function: Mapping[str, Sequence[CombinedResult]]) -> str:
    """Says of a survivor that nothing else was measured of its function, which then gets no line of its own."""
    if entry.function is None or len(by_function[entry.function]) > 1:
        return ""
    return f", the only mutant tested in {_short_function_name(entry.function)}"


def _tests_that_kill_nothing(scored: Sequence[CombinedResult], spared: Collection[str]) -> list[str]:
    covering = dict.fromkeys(test for entry in scored for test in entry.covered_by)
    killing = {test for entry in scored for test in entry.killed_by}
    return [test for test in covering if test not in killing and test not in spared]


def action_items(combined: Sequence[CombinedResult], limit: int | None, spared: Collection[str] = ()) -> list[str]:
    """What to do about the results, the widest findings first.

    `spared` names the tests that were not given every mutant they cover, because an earlier test had killed it:
    what such a test detects is unknown, so it is not said to kill nothing.
    """
    scored = [entry for entry in combined if entry.state in SCORED_STATES]
    # A mutant in an assertion says nothing of whether the tests check what its function does.
    by_function = _by_function([entry for entry in scored if entry.assertion is None])
    items = [
        *(
            f"{_short_function_name(function)} is pseudo-tested: {len(entries)} mutants survive in it and none is "
            "detected, so nothing checks its result"
            for function, entries in by_function.items()
            if _is_pseudo_tested(entries)
        ),
        *(
            f"test {test} kills nothing: its assertions never fail on a mutant"
            for test in _tests_that_kill_nothing(scored, spared)
        ),
        *(group.summary() for group in find_assertions(scored)),
        *(
            f"{entry.mutant.file}:{entry.mutant.line} {_change(entry)} survived{_survivor_label(entry)}"
            f"{_alone_in_its_function(entry, by_function)}: {hint(entry)}"
            for entry in scored
            if entry.state is MutantState.SURVIVED and entry.assertion is None
        ),
    ]
    return items[:limit]


def _markdown_cell(text: str) -> str:
    return text.replace("|", "\\|")


def _markdown_threshold(score: float | None, threshold: float | None) -> str:
    if threshold is None or score is None:
        return ""
    if score * 100 < threshold:
        return f" ❌ below the {threshold:g}% threshold"
    return f" ✅ meets the {threshold:g}% threshold"


def assertion_note(combined: Sequence[CombinedResult]) -> str | None:
    """The score without the mutants in the calls of assertion macros, when the score counts any.

    A passing test detects a changed assertion only when it then fails, so these mutants measure something else than
    the others do. The score counts them, and this gives it without them.
    """
    inside = [entry.state for entry in combined if entry.assertion is not None and entry.state in SCORED_STATES]
    if not inside:
        return None
    score = mutation_score(entry.state for entry in combined if entry.assertion is None)
    return (
        f"{format_score(score)} without the {plural(len(inside), 'mutant')} in assertion macros, "
        f"{inside.count(MutantState.SURVIVED)} of which survived"
    )


def _markdown_counts(combined: Sequence[CombinedResult]) -> str:
    states = [entry.state for entry in combined]
    counts = ", ".join(f"{state} {states.count(state)}" for state in MutantState if state in states)
    return f"{len(combined)} mutant{'' if len(combined) == 1 else 's'}: {counts}"


def _markdown_file_table(combined: Sequence[CombinedResult]) -> list[str]:
    return [
        "| File | Mutants | Detected | Survived | Score |",
        "| --- | ---: | ---: | ---: | ---: |",
        *(
            f"| `{_markdown_cell(row.file)}` | {row.mutants} | {row.detected} | {row.survived} | {format_score(row.score)} |"
            for row in file_scores(combined)
        ),
    ]


def _markdown_patterns(combined: Sequence[CombinedResult]) -> list[str]:
    lines = pattern_lines(combined)
    if not lines:
        return []
    return ["", "### Patterns", "", *(f"- {line}" for line in lines)]


def _markdown_survivors(combined: Sequence[CombinedResult]) -> list[str]:
    survivors = [entry for entry in combined if entry.state is MutantState.SURVIVED]
    if not survivors:
        return []
    return [
        "",
        f"### Survivors ({len(survivors)})",
        "",
        *(
            f"- `{entry.mutant.file}:{entry.mutant.line}:{entry.mutant.column}` "
            f"{_change(entry)}{_survivor_label(entry)}: {hint(entry)}"
            for entry in survivors
        ),
    ]


NO_MUTANTS = "No mutants were generated."


def markdown_summary(
    combined: Sequence[CombinedResult],
    threshold: float | None,
    no_mutants: str = NO_MUTANTS,
    notes: Sequence[str] = (),
) -> str:
    """A summary for CI pages such as `$GITHUB_STEP_SUMMARY` or a pull request comment.

    `no_mutants` says why there is nothing to show, so an empty run doesn't read like a clean one; `notes` say what
    the run could not mutate.
    """
    heading = [f"## {NAME} mutation testing", ""]
    note_lines = [line for note in notes for line in ("", f"⚠️ {note}")]
    if not combined:
        return "\n".join([*heading, f"**Nothing was mutation tested.** {no_mutants}", *note_lines]) + "\n"
    score = mutation_score(entry.state for entry in combined)
    without_assertions = assertion_note(combined)
    lines = [
        *heading,
        f"**Mutation score: {format_score(score)}**{_markdown_threshold(score, threshold)}",
        *([] if without_assertions is None else ["", without_assertions]),
        "",
        _markdown_counts(combined),
        *note_lines,
        "",
        *_markdown_file_table(combined),
        *_markdown_patterns(combined),
        *_markdown_survivors(combined),
    ]
    return "\n".join(lines) + "\n"


def _mutant_element(entry: CombinedResult) -> dict[str, Any]:
    mutant = entry.mutant
    return {
        "id": mutant.id,
        "mutatorName": mutant.operator,
        "replacement": mutant.replacement,
        "location": {
            "start": {"line": mutant.line, "column": mutant.column},
            "end": {"line": mutant.line, "column": mutant.end_column},
        },
        "status": MUTATION_TESTING_ELEMENTS_STATUS[entry.state],
        "statusReason": str(entry.state),
        "killedBy": list(entry.killed_by),
        "coveredBy": list(entry.covered_by),
        **({} if entry.assertion is None else {"description": f"in a call of {entry.assertion}"}),
    }


def mutation_testing_elements(combined: Sequence[CombinedResult], sources: Mapping[str, str]) -> dict[str, Any]:
    """The report in the mutation-testing-elements schema, plus the `patterns` found in the run, for tools and agents."""
    files: dict[str, Any] = {}
    for entry in combined:
        file_report = files.setdefault(
            entry.mutant.file, {"language": "cpp", "source": sources[entry.mutant.file], "mutants": []}
        )
        file_report["mutants"].append(_mutant_element(entry))
    return {
        "schemaVersion": "1",
        "thresholds": {"high": 80, "low": 60},
        "files": files,
        "patterns": patterns_json(combined),
    }


PreviousResults = dict[tuple[str, str], tuple[MutantState, SurvivorKind | None]]


class EventLog:
    def __init__(self, path: Path, echo: TextIO | None = None, resume: bool = False) -> None:
        self.path = path
        self.echo = echo
        self.resume = resume
        self._previous: PreviousResults = {}
        self._file: TextIO | None = None

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.resume and self.path.is_file():
            self._previous = self._read_results()
        self._file = self.path.open("a" if self.resume else "w", encoding="utf-8")
        return self

    def __exit__(
        self, kind: type[BaseException] | None, value: BaseException | None, traceback: TracebackType | None
    ) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def _read_results(self) -> PreviousResults:
        results: PreviousResults = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event["event"] == "mutant":
                survivor = event.get("survivor")
                results[(event["test"], event["id"])] = (
                    MutantState(event["state"]),
                    None if survivor is None else SurvivorKind(survivor),
                )
        return results

    def previous_results(self) -> PreviousResults:
        return self._previous

    def emit(self, event: str, **fields: Any) -> None:
        if self._file is None:
            raise RuntimeError("EventLog used outside its `with` block")
        line = json.dumps({"event": event, **fields}, ensure_ascii=False)
        self._file.write(line + "\n")
        self._file.flush()
        if self.echo is not None:
            print(line, file=self.echo, flush=True)
