"""Mutant generation: an engine finds the operators, the replacement table turns each one into mutants."""

import enum
import fnmatch
import hashlib
import re
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass

from . import cppcheck_engine, tree_sitter_engine
from .lexer import Token, TokenKind, closing_bracket, nesting_change, tokenize
from .operator_sites import EngineError, OperatorSite, ParsingEngine

REPLACEMENTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "<": ("ror", ("<=", ">=")),
    "<=": ("ror", ("<", ">")),
    ">": ("ror", (">=", "<=")),
    ">=": ("ror", (">", "<")),
    "==": ("ror", ("!=",)),
    "!=": ("ror", ("==",)),
    "&&": ("lcr", ("||",)),
    "||": ("lcr", ("&&",)),
    "+": ("aor", ("-",)),
    "-": ("aor", ("+",)),
    "*": ("aor", ("/",)),
    "/": ("aor", ("*",)),
    "%": ("aor", ("*",)),
    "+=": ("asr", ("-=",)),
    "-=": ("asr", ("+=",)),
    "*=": ("asr", ("/=",)),
    "/=": ("asr", ("*=",)),
}

BINARY_ONLY = frozenset({"+", "-", "*", "/", "%"})
TEMPLATE_BRACKETS = frozenset({"<", ">", ">>"})

# Keywords after which an operator is unary or a declarator, never a binary operator.
NON_OPERAND_KEYWORDS = frozenset(
    {
        "auto",
        "bool",
        "case",
        "char",
        "char8_t",
        "char16_t",
        "char32_t",
        "co_return",
        "co_yield",
        "const",
        "constexpr",
        "default",
        "delete",
        "do",
        "double",
        "else",
        "float",
        "int",
        "long",
        "new",
        "noexcept",
        "operator",
        "return",
        "short",
        "signed",
        "sizeof",
        "throw",
        "unsigned",
        "void",
        "volatile",
        "wchar_t",
    }
)
TEMPLATE_ARGUMENT_TOKENS = frozenset({"::", ",", "*", "&", "<", ">", ">>", "...", "(", ")"})

MUTATE_OFF = "mutate-off"
# A name, in a string that holds one letter for each token: see `_letter`.
QUALIFIED_NAME = re.compile(r"n(?::n)*")


class Engine(enum.StrEnum):
    AUTO = "auto"
    CPPCHECK = "cppcheck"
    TREE_SITTER = "tree-sitter"
    LEXER = "lexer"


# What `auto` picks: the first engine that is installed, most precise first.
ENGINE_PREFERENCE = (Engine.CPPCHECK, Engine.TREE_SITTER, Engine.LEXER)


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


def _is_operand_end(token: Token) -> bool:
    if token.kind is TokenKind.IDENTIFIER:
        return token.text not in NON_OPERAND_KEYWORDS
    if token.kind is TokenKind.OPERATOR:
        return token.text in (")", "]")
    return token.kind is not TokenKind.COMMENT


def _closing_bracket(tokens: Sequence[Token], opening: int) -> int | None:
    depth = 0
    for index in range(opening, len(tokens)):
        token = tokens[index]
        if token.kind is TokenKind.OPERATOR and token.text not in TEMPLATE_ARGUMENT_TOKENS:
            return None
        if token.kind in (TokenKind.STRING, TokenKind.CHAR) or token.text == "&&":
            return None
        depth += {"<": 1, ">": -1, ">>": -2}.get(token.text, 0)
        if depth <= 0:
            return index
    return None


def _template_bracket_indices(tokens: Sequence[Token]) -> set[int]:
    brackets: set[int] = set()
    for index, token in enumerate(tokens):
        if token.text != "<" or index == 0 or index in brackets:
            continue
        previous = tokens[index - 1]
        if previous.kind is not TokenKind.IDENTIFIER or previous.text == "operator":
            continue
        closing = _closing_bracket(tokens, index)
        if closing is not None:
            brackets.update(
                position for position in range(index, closing + 1) if tokens[position].text in TEMPLATE_BRACKETS
            )
    return brackets


def _mutable_tokens(tokens: Sequence[Token]) -> Iterator[Token]:
    template_brackets = _template_bracket_indices(tokens)
    for index, token in enumerate(tokens):
        if token.kind is not TokenKind.OPERATOR or token.text not in REPLACEMENTS or index in template_brackets:
            continue
        previous = tokens[index - 1] if index > 0 else None
        if previous is not None and previous.text == "operator":
            continue
        if token.text in BINARY_ONLY and (previous is None or not _is_operand_end(previous)):
            continue
        yield token


def lexer_sites(source: str) -> list[OperatorSite]:
    code = [token for token in tokenize(source) if token.kind is not TokenKind.COMMENT]
    return [OperatorSite(token.text, token.line, token.column, token.offset) for token in _mutable_tokens(code)]


PARSING_ENGINES: dict[Engine, ParsingEngine] = {
    Engine.CPPCHECK: cppcheck_engine,
    Engine.TREE_SITTER: tree_sitter_engine,
}


def engine_is_available(engine: Engine) -> bool:
    return engine not in PARSING_ENGINES or PARSING_ENGINES[engine].is_available()


def resolve_engine(requested: Engine) -> Engine:
    """The engine `requested` names, or the best installed one for `auto`; raises EngineError if it is missing."""
    if requested is Engine.AUTO:
        return next(engine for engine in ENGINE_PREFERENCE if engine_is_available(engine))
    if not engine_is_available(requested):
        raise EngineError(PARSING_ENGINES[requested].MISSING)
    return requested


def fallback_engine(engine: Engine) -> Engine | None:
    """The best installed engine less precise than `engine`, for the sources `engine` cannot parse."""
    later = ENGINE_PREFERENCE[ENGINE_PREFERENCE.index(engine) + 1 :]
    return next((candidate for candidate in later if engine_is_available(candidate)), None)


def operator_sites(engine: Engine, source: str) -> list[OperatorSite]:
    resolved = resolve_engine(engine)
    if resolved is Engine.LEXER:
        return lexer_sites(source)
    return PARSING_ENGINES[resolved].operator_sites(source)


def mutants_at(
    file: str,
    sites: Sequence[OperatorSite],
    lines: Collection[int] | None = None,
    max_per_line: int | None = None,
) -> list[Mutant]:
    mutants: list[Mutant] = []
    per_line: dict[int, int] = {}
    for site in sites:
        if site.text not in REPLACEMENTS or (lines is not None and site.line not in lines):
            continue
        operator, replacements = REPLACEMENTS[site.text]
        for replacement in replacements:
            if max_per_line is not None and per_line.get(site.line, 0) >= max_per_line:
                break
            per_line[site.line] = per_line.get(site.line, 0) + 1
            mutants.append(Mutant(file, site.line, site.column, site.offset, operator, site.text, replacement))
    return mutants


def generate_mutants(
    file: str,
    source: str,
    lines: Collection[int] | None = None,
    max_per_line: int | None = None,
    engine: Engine = Engine.LEXER,
) -> list[Mutant]:
    return mutants_at(file, operator_sites(engine, source), lines, max_per_line)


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


def _is_operator(tokens: Sequence[Token], index: int, text: str) -> bool:
    return index < len(tokens) and tokens[index].kind is TokenKind.OPERATOR and tokens[index].text == text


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
    if _is_operator(tokens, last + 1, "("):
        closing = closing_bracket(tokens, last + 1)
        if closing is None:
            return None
        end = closing
    streamed = end + 1
    if _is_operator(tokens, streamed, "<<"):
        return tokens[start].offset, _statement_end(tokens, streamed, source_length)
    return None if end == last else (tokens[start].offset, tokens[end].offset + 1)


@dataclass(frozen=True, slots=True)
class Suppressions:
    """Where one source's mutants are suppressed."""

    # The lines that carry a `// mutate-off` comment.
    lines: frozenset[int] = frozenset()
    # From an arid name to the end of its call, as offsets: the first one in it and the first one after it.
    calls: tuple[tuple[int, int], ...] = ()

    def reason(self, mutant: Mutant) -> str | None:
        """Why `mutant` is suppressed, or None when it is not."""
        if mutant.line in self.lines:
            return "line suppressed by a mutate-off comment"
        if any(start <= mutant.offset < end for start, end in self.calls):
            return "inside a call that an arid pattern matches"
        return None


def suppressions(source: str, arid: Sequence[str]) -> Suppressions:
    """What `// mutate-off` comments and the calls of names matching an `arid` pattern suppress in `source`."""
    tokens = tokenize(source)
    lines = frozenset(token.line for token in tokens if token.kind is TokenKind.COMMENT and MUTATE_OFF in token.text)
    code = [token for token in tokens if token.kind is not TokenKind.COMMENT]
    ranges = (
        _arid_range(code, start, last, len(source))
        for start, last, name in _qualified_names(code)
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in arid)
    )
    return Suppressions(lines, tuple(found for found in ranges if found is not None))
