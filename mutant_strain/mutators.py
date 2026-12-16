"""Mutant generation: an engine finds the operators, the replacement table turns each one into mutants."""

import bisect
import enum
import fnmatch
import hashlib
import re
from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from . import cppcheck_engine, lexer_engine, tree_sitter_engine
from .lexer import Token, TokenKind, closing_bracket, compiled, is_operator, nesting_change, tokenize
from .operator_sites import EngineError, OperatorSite, ParsingEngine, Preprocessing
from .replacements import NEGATIONS, OPERATOR_CLASSES, RANKS, REPLACEMENTS
from .statements import LEFT_AT_ONCE, STATEMENT_DELETION, StatementSite, is_c_source, statement_sites
from .streams import SHIFTS, stream_operators

MUTATE_OFF = "mutate-off"
# The operators that do arithmetic, in a value and in an assignment.
ARITHMETIC = frozenset(text for text, (operator, _) in REPLACEMENTS.items() if operator in ("aor", "asr"))
# A name, in a string that holds one letter for each token: see `_letter`.
QUALIFIED_NAME = re.compile(r"n(?::n)*")


class Engine(enum.StrEnum):
    AUTO = "auto"
    CPPCHECK = "cppcheck"
    TREE_SITTER = "tree-sitter"
    LEXER = "lexer"


# What `auto` picks: tree-sitter when it is installed, and the lexer otherwise. Neither refuses a source. cppcheck is
# left to those who ask for it: on real projects it found fewer of the mutants that compile than either of the two,
# and it could not parse a third of the files.
ENGINE_PREFERENCE = (Engine.TREE_SITTER, Engine.LEXER)


@dataclass(frozen=True, slots=True)
class Mutant:
    file: str
    line: int
    column: int
    offset: int
    operator: str
    original: str
    replacement: str

    @property
    def end_column(self) -> int:
        return self.column + len(self.original)

    @property
    def key(self) -> str:
        """Everything that identifies this mutant; `id` is a short hash of it."""
        return f"{self.file}:{self.line}:{self.column}:{self.original}:{self.replacement}"

    @property
    def id(self) -> str:
        return hashlib.sha1(self.key.encode(), usedforsecurity=False).hexdigest()[:8]


PARSING_ENGINES: dict[Engine, ParsingEngine] = {
    Engine.CPPCHECK: cppcheck_engine,
    Engine.TREE_SITTER: tree_sitter_engine,
}


def unavailable(engine: Engine) -> str | None:
    """Why `engine` cannot run here, or None when it can: the lexer always can."""
    return PARSING_ENGINES[engine].unavailable() if engine in PARSING_ENGINES else None


def resolve_engine(requested: Engine) -> Engine:
    """The engine `requested` names, or the one `auto` prefers of those that can run; raises EngineError with why the
    one it names cannot."""
    if requested is Engine.AUTO:
        return next(engine for engine in ENGINE_PREFERENCE if unavailable(engine) is None)
    problem = unavailable(requested)
    if problem is not None:
        raise EngineError(problem)
    return requested


def _compiled_only(tokens: Sequence[Token], sites: list[OperatorSite]) -> list[OperatorSite]:
    """`sites` without those that are no token of the compiled code.

    A parser that could not place what is around them reads the words of a string, or the condition of a directive,
    as an expression.
    """
    compiled_tokens = {token.offset: token.text for token in tokens}
    return [site for site in sites if compiled_tokens.get(site.offset) == site.text]


def _shifts_only(tokens: Sequence[Token], sites: list[OperatorSite]) -> list[OperatorSite]:
    """`sites` without the `<<` and `>>` that write to a stream or read from one: no engine tells those from shifts."""
    if not any(site.text in SHIFTS for site in sites):
        return sites
    streams = stream_operators(tokens, lexer_engine.template_bracket_indices(tokens))
    return [site for site in sites if site.offset not in streams]


def _numbers_only(tokens: Sequence[Token], sites: list[OperatorSite]) -> list[OperatorSite]:
    """`sites` without the arithmetic on a string literal: no engine knows what the other operand is.

    A `+` or `+=` beside a string literal joins strings, and a string has no `-`: the mutant would never compile.
    """
    beside_a_string = {
        token.offset
        for before, token, after in zip(tokens, tokens[1:], tokens[2:])
        if TokenKind.STRING in (before.kind, after.kind)
    }
    return [site for site in sites if site.text not in ARITHMETIC or site.offset not in beside_a_string]


def operator_sites(engine: Engine, source: str, preprocessing: Preprocessing | None = None) -> list[OperatorSite]:
    """The operators of `source` as `engine` finds them, without those that the tokens around them rule out.

    `preprocessing` says how the build reads `source`, for an engine that preprocesses it.
    """
    resolved = resolve_engine(engine)
    if resolved is Engine.LEXER:
        found = lexer_engine.operator_sites(source)
    else:
        found = PARSING_ENGINES[resolved].operator_sites(source, preprocessing)
    tokens = compiled(tokenize(source))
    return _numbers_only(tokens, _shifts_only(tokens, _compiled_only(tokens, found)))


def mutants_at(
    file: str,
    sites: Sequence[OperatorSite],
    lines: Collection[int] | None = None,
    max_per_line: int | None = None,
    operators: Collection[str] = OPERATOR_CLASSES,
    statements: Sequence[StatementSite] = (),
) -> list[Mutant]:
    """The mutants of the `sites` and `statements` on `lines` that belong to one of the classes `operators`.

    A mutant of a statement counts as on the line that reaches it. Where `max_per_line` leaves out mutants of a line,
    those of the classes of the highest rank in `EFFECTIVENESS` stay, and of one rank those of its operators first.
    """
    mutants = [
        mutant
        for reached, mutant in (
            *_operator_mutants(file, sites, operators),
            *_statement_mutants(file, statements, operators),
        )
        if lines is None or reached in lines
    ]
    if max_per_line is not None:
        per_line: Counter[int] = Counter()
        kept: list[Mutant] = []
        for mutant in sorted(mutants, key=lambda mutant: RANKS[mutant.operator]):
            if per_line[mutant.line] < max_per_line:
                per_line[mutant.line] += 1
                kept.append(mutant)
        mutants = kept
    return sorted(mutants, key=lambda mutant: mutant.offset)


def _operator_mutants(
    file: str, sites: Sequence[OperatorSite], operators: Collection[str]
) -> Iterator[tuple[int, Mutant]]:
    """The mutants of the operators at `sites` of the classes `operators`, each with its line."""
    for site in sites:
        table = NEGATIONS if site.negates else REPLACEMENTS
        if site.text not in table:
            continue
        operator, replacements = table[site.text]
        if operator in operators:
            for replacement in replacements:
                yield site.line, Mutant(file, site.line, site.column, site.offset, operator, site.text, replacement)


def _statement_mutants(
    file: str, statements: Sequence[StatementSite], operators: Collection[str]
) -> Iterator[tuple[int, Mutant]]:
    """The mutants of `statements` of the classes `operators`, each with the line that reaches it."""
    for site in statements:
        if site.operator in operators:
            mutant = Mutant(file, site.line, site.column, site.offset, site.operator, site.original, site.replacement)
            yield site.reached, mutant


def generate_mutants(
    file: str,
    source: str,
    lines: Collection[int] | None = None,
    max_per_line: int | None = None,
    engine: Engine = Engine.LEXER,
    operators: Collection[str] = OPERATOR_CLASSES,
    assertions: Sequence[str] = (),
) -> list[Mutant]:
    """The mutants of `source`, the text of `file`: see `mutants_at`, and `statement_sites` for `assertions`."""
    statements = statement_sites(source, is_c_source(file), assertions)
    return mutants_at(file, operator_sites(engine, source), lines, max_per_line, operators, statements)


def skips_a_statement(mutant: Mutant) -> bool:
    """Whether `mutant` skips one statement, rather than the whole body of a function."""
    return mutant.operator == STATEMENT_DELETION and mutant.replacement != LEFT_AT_ONCE


def describe_mutant(mutant: Mutant) -> str:
    return (
        f"{mutant.file}:{mutant.line}:{mutant.column} [{mutant.operator}] `{mutant.original}` → `{mutant.replacement}`"
    )


def apply_mutant(source: str, mutant: Mutant) -> str:
    end = mutant.offset + len(mutant.original)
    if source[mutant.offset : end] != mutant.original:
        raise ValueError(f"{mutant.file}:{mutant.line}:{mutant.column}: source does not contain `{mutant.original}`")
    return source[: mutant.offset] + mutant.replacement + source[end:]


def _qualified_names(tokens: Sequence[Token]) -> Iterator[tuple[int, int, str]]:
    """Each name of `tokens`, `a` or `a::b::c`, with where it starts and where its last token is."""
    letters = "".join(_letter(token) for token in tokens)
    for name in QUALIFIED_NAME.finditer(letters):
        parts = tokens[name.start() : name.end() : 2]
        yield name.start(), name.end() - 1, "::".join(part.text for part in parts)


def _letter(token: Token) -> str:
    """What `token` is to a qualified name: `n` for a name, `:` for the `::` between two, `.` for anything else."""
    if token.kind is TokenKind.IDENTIFIER:
        return "n"
    return ":" if token.kind is TokenKind.OPERATOR and token.text == "::" else "."


def _statement_end(tokens: Sequence[Token], index: int, source_length: int) -> int:
    """The offset at which the statement around `tokens[index]` ends: its `;`, or the bracket that closes around it."""
    depth = 0
    for token in tokens[index:]:
        depth += nesting_change(token)
        if depth < 0 or (depth == 0 and token.kind is TokenKind.OPERATOR and token.text == ";"):
            return token.offset
    return source_length


def _arid_range(tokens: Sequence[Token], start: int, last: int, source_length: int) -> tuple[int, int] | None:
    """The offsets that the arid name in `tokens[start]` to `tokens[last]` suppresses, or None when it has no use.

    That is its call, up to the closing parenthesis, and what is streamed into the call or the name with `<<`, as
    stream-style logging does, up to the end of the statement.
    """
    end = last
    if is_operator(tokens, last + 1, "("):
        closing = closing_bracket(tokens, last + 1)
        if closing is None:
            return None
        end = closing
    streamed = end + 1
    if is_operator(tokens, streamed, "<<"):
        return tokens[start].offset, _statement_end(tokens, streamed, source_length)
    return None if end == last else (tokens[start].offset, tokens[end].offset + 1)


# The words that a compiler turns into a branch of the code.
DECISIONS = frozenset({"if", "while", "for", "switch", "?", "&&", "||"})


@dataclass(frozen=True, slots=True)
class Suppressions:
    """Where one source's mutants are suppressed, where they lie in an assertion, and the decisions of its lines."""

    # The lines that carry a `// mutate-off` comment.
    lines: frozenset[int] = frozenset()
    # From an arid name to the end of its call, as offsets: the first one in it and the first one after it.
    calls: tuple[tuple[int, int], ...] = ()
    # The calls of assertion macros, as offsets like those of `calls`, each with the name that is called.
    assertions: tuple[tuple[int, int, str], ...] = ()
    # How many decisions each line holds that holds one: see `_decisions`.
    decisions: Mapping[int, int] = field(default_factory=dict)

    def reason(self, mutant: Mutant) -> str | None:
        """Why `mutant` is suppressed, or None when it is not."""
        if mutant.line in self.lines:
            return "line suppressed by a mutate-off comment"
        if any(start <= mutant.offset < end for start, end in self.calls):
            return "inside a call that an arid pattern matches"
        return None

    def assertion(self, mutant: Mutant) -> str | None:
        """The assertion macro whose call `mutant` lies in, or None when it lies in none."""
        return next((name for start, end, name in self.assertions if start <= mutant.offset < end), None)

    def decisions_on(self, line: int) -> int:
        """How many decisions `line` holds."""
        return self.decisions.get(line, 0)


def _calls(code: Sequence[Token], source_length: int, patterns: Sequence[str]) -> Iterator[tuple[int, int, str]]:
    """The calls in `code` of the names that match one of `patterns`: where each starts and ends, and its name."""
    for start, last, name in _qualified_names(code):
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns):
            found = _arid_range(code, start, last, source_length)
            if found is not None:
                yield (*found, name)


def _decisions(code: Sequence[Token], assertions: Sequence[tuple[int, int, str]]) -> dict[int, int]:
    """How many decisions each line of `code` holds: what a compiler turns into a branch that tests can take both ways.

    Those are the words of `DECISIONS` and the calls of `assertions`, which come in the order of the source. A
    compiler gives all the code of the call of a macro the line of its name, so a decision inside the call of an
    assertion counts for the line where the call starts.
    """
    starts = [start for start, _, _ in assertions]
    lines: dict[int, int] = {}
    counted: dict[int, int] = {}
    for token in code:
        call = bisect.bisect_right(starts, token.offset) - 1
        inside = call >= 0 and token.offset < assertions[call][1]
        if inside and token.offset == starts[call]:
            lines[call] = token.line
        elif token.text not in DECISIONS:
            continue
        line = lines[call] if inside else token.line
        counted[line] = counted.get(line, 0) + 1
    return counted


def suppressions(source: str, arid: Sequence[str], assertions: Sequence[str] = ()) -> Suppressions:
    """What `// mutate-off` comments and the calls of names matching an `arid` pattern suppress in `source`.

    The calls of names matching one of `assertions` suppress nothing: they are found so that a mutant in one of them
    can be told apart.
    """
    tokens = tokenize(source)
    lines = frozenset(token.line for token in tokens if token.kind is TokenKind.COMMENT and MUTATE_OFF in token.text)
    code = compiled(tokens)
    arid_calls = tuple((start, end) for start, end, _ in _calls(code, len(source), arid))
    asserted = tuple(_calls(code, len(source), assertions))
    return Suppressions(lines, arid_calls, asserted, _decisions(code, asserted))
