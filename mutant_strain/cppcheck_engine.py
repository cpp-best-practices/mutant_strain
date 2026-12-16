"""The `cppcheck` engine: operators from the abstract syntax tree in cppcheck's `--dump` output.

cppcheck is the only engine that knows types: those of the standard library, of the source, and of the headers of
the project when the build says where they are. Its types rule out an operator whose replacement cannot compile.
Where a type is unknown `Type* name` is a product for it, so the lexer is asked whether a `*`, `&` or `&&` stands
where a declarator does.

The lexer also says where cppcheck cannot: cppcheck gives the arguments of a macro of the source the position of
its call, and the dump lacks the preprocessor branches that the build does not compile, or, read without the build,
those that depend on a definition.
"""

import re
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from . import NAME, lexer_engine
from .declarations import DECLARATORS
from .lexer import Token, branch_points, closing_bracket, compiled, is_operator, tokenize
from .operator_sites import SOURCE_ENCODING, SOURCE_ERRORS, EngineError, LineIndex, OperatorSite, Preprocessing
from .replacements import NEGATIONS, REPLACEMENTS, STEPS

CPPCHECK = "cppcheck"
MISSING = "the cppcheck engine needs cppcheck on PATH"
# The oldest cppcheck that the engine supports (#143): 2.7 to 2.10 do not say that they cannot expand a macro, and dump
# what they made of the file, and 2.11 and 2.12 cannot read a source of zlib.
OLDEST_VERSION = (2, 13)
TOO_OLD = f"the cppcheck engine needs cppcheck {OLDEST_VERSION[0]}.{OLDEST_VERSION[1]} or later"
VERSION = re.compile(r"Cppcheck (\d+)\.(\d+)")
SOURCE_NAME = "source.cpp"
DUMP_SUFFIX = ".dump"
MAIN_FILE_INDEX = "0"
# One line per message on stderr: cppcheck still exits 0 and writes a dump when it cannot parse a configuration,
# but leaves that configuration out of the dump, so only these messages tell a failed parse from a file without operators.
# The file is that of the source, or that of a header of the project that it includes.
FIELD_SEPARATOR = "\t"
MESSAGE_TEMPLATE = FIELD_SEPARATOR.join(("{file}", "{line}", "{id}", "{message}"))
# The ids of cppcheck's InternalError types, each of which means cppcheck gave up on a configuration, and of the
# `#error` that stops the only configuration: a header that checks what was included before it, read alone.
PARSE_FAILURE_IDS = frozenset(
    {
        "syntaxError",
        "unknownMacro",
        "internalAstError",
        "internalError",
        "cppcheckLimit",
        "instantiationError",
        "preprocessorErrorDirective",
    }
)


# The tests of what a compiler supports that cppcheck cannot evaluate, which it also evaluates after a `defined` that
# says they are missing: each says that the feature is missing, so the header takes the way that needs none. They are
# no macros, so the compiler does not list them with the others.
FEATURE_TESTS = tuple(
    f"-D{test}(x)=0"
    for test in (
        "__has_attribute",
        "__has_builtin",
        "__has_c_attribute",
        "__has_constexpr_builtin",
        "__has_cpp_attribute",
        "__has_declspec_attribute",
        "__has_embed",
        "__has_extension",
        "__has_feature",
        "__has_include_next",
        "__has_warning",
        "__is_identifier",
    )
)


def unavailable() -> str | None:
    """Why the engine cannot use the cppcheck on PATH: there is none, or it is older than `OLDEST_VERSION`, or it does
    not say which version it is."""
    try:
        completed = subprocess.run([CPPCHECK, "--version"], capture_output=True, text=True, check=False)
    except OSError:
        return MISSING
    printed = completed.stdout.strip()
    version = VERSION.match(printed)
    if version is None or (int(version[1]), int(version[2])) < OLDEST_VERSION:
        return f'{TOO_OLD}: `cppcheck --version` says "{printed}"'
    return None


def cppcheck_command(path: Path, preprocessing: Preprocessing | None = None) -> list[str]:
    """The command that dumps `path`: read alone, as C++, or as the build reads it when `preprocessing` says how.

    Given definitions, cppcheck reads only the configuration that they choose, which is the one that the build compiles.
    """
    if preprocessing is None:
        return [CPPCHECK, "--dump", "--quiet", "--language=c++", f"--template={MESSAGE_TEMPLATE}", str(path)]
    language = "c" if preprocessing.is_c else "c++"
    folders = [f"-I{folder}" for folder in preprocessing.include_dirs]
    settings = [*folders, *preprocessing.definitions, *FEATURE_TESTS]
    return [
        CPPCHECK,
        "--dump",
        "--quiet",
        f"--language={language}",
        f"--template={MESSAGE_TEMPLATE}",
        *settings,
        str(path),
    ]


def parse_failures(stderr: str, source: str) -> list[str]:
    """cppcheck's reasons for giving up on a configuration, among the messages in `stderr`.

    A reason in a header that `source`, the file that cppcheck read, includes names that header.
    """
    failures: list[str] = []
    for message in stderr.splitlines():
        fields = message.split(FIELD_SEPARATOR, 3)
        if len(fields) == 4 and fields[2] in PARSE_FAILURE_IDS:
            file, line, failure_id, text = fields
            where = f"line {line}" if file == source else f"{file}:{line}"
            failures.append(f"{where}: {text} [{failure_id}]")
    return failures


def run_dump(source: str, preprocessing: Preprocessing | None = None) -> str:
    """cppcheck's dump of `source`, analyzed in a scratch folder so the project is never touched.

    `preprocessing` says how the build reads it; without it, cppcheck reads it alone.
    """
    with tempfile.TemporaryDirectory(prefix=f"{NAME}-cppcheck-") as directory:
        path = Path(directory) / SOURCE_NAME
        path.write_bytes(source.encode(SOURCE_ENCODING, SOURCE_ERRORS))
        try:
            command = cppcheck_command(path, preprocessing)
            result = subprocess.run(command, capture_output=True, text=True, check=False)
        except OSError as error:
            raise EngineError(f"{MISSING}: {error}") from error
        dump = path.with_name(path.name + DUMP_SUFFIX)
        if not dump.is_file():
            raise EngineError(f"cppcheck wrote no dump (exit code {result.returncode}): {result.stderr.strip()}")
        failures = parse_failures(result.stderr, str(path))
        if failures:
            raise EngineError(f"cppcheck cannot parse it, {failures[0]}")
        return dump.read_bytes().decode(SOURCE_ENCODING, SOURCE_ERRORS)


def _main_file_name(root: ElementTree.Element) -> str | None:
    """The analyzed file; cppcheck lists it first among the raw tokens, inside or beside the configurations."""
    return next((file.get("name") for file in root.iter("file") if file.get("index") == MAIN_FILE_INDEX), None)


def _is_in_main_file(token: ElementTree.Element, main_file: str | None) -> bool:
    file_index = token.get("fileIndex")
    if file_index is not None:
        return file_index == MAIN_FILE_INDEX
    return token.get("file") == main_file


# The attributes of a token that say what cppcheck found of its type.
TYPE = "valueType-type"
NAMED_TYPE = "valueType-originalTypeName"
# cppcheck gives the difference of two pointers this name, whatever they point to.
POINTER_DIFFERENCE = "ptrdiff_t"
# The attributes of a token that name its operands. A `++` or a `--` has the first one alone.
OPERANDS = ("astOperand1", "astOperand2")
STEP_OPERANDS = OPERANDS[:1]
# An operand that the dump does not hold: it has no type, and says nothing.
UNTYPED = ElementTree.Element("token")
ARITHMETIC = frozenset(
    operator for operator, (operator_class, _) in REPLACEMENTS.items() if operator_class in ("aor", "asr")
)


def _is_a_difference(operand: ElementTree.Element) -> bool:
    """Whether the type of `operand` is written as a `ptrdiff_t`, that of `std` too."""
    name = operand.get(NAMED_TYPE)
    return name is not None and name.endswith(POINTER_DIFFERENCE)


def _subtracts_positions(token: ElementTree.Element, operands: Sequence[ElementTree.Element]) -> bool:
    """Whether the `-` in `token` is between two pointers or two iterators, whose sum does not compile.

    A difference with an operand that is a `ptrdiff_t` has that name from its operand, and is arithmetic.
    """
    is_named_here = token.get(NAMED_TYPE) == POINTER_DIFFERENCE and not any(map(_is_a_difference, operands))
    return is_named_here or [operand.get(TYPE) for operand in operands] == ["iterator", "iterator"]


def _compiles_when_replaced(token: ElementTree.Element, tokens: Mapping[str | None, ElementTree.Element]) -> bool:
    """Whether the types that cppcheck found for the operands of `token` allow what replaces the operator."""
    operands = [tokens.get(token.get(key), UNTYPED) for key in OPERANDS]
    operator = token.get("str")
    if operator == "-" and _subtracts_positions(token, operands):
        return False
    # A string is the container with a `+`, and no container has a `-`.
    return operator not in ARITHMETIC or all(operand.get(TYPE) != "container" for operand in operands)


def _is_an_operator(token: ElementTree.Element, declared_names: frozenset[str]) -> bool:
    """An operator that can be replaced, written by the user (not by a macro) with its operands: two, or the one of a
    `++` or `--`.

    No operand is a name being declared, like `p` in `T *p`.
    """
    text = token.get("str")
    operands = [token.get(key) for key in (STEP_OPERANDS if text in STEPS else OPERANDS)]
    return (
        text in REPLACEMENTS
        and token.get("macroName") is None
        and all(operand is not None for operand in operands)
        and not any(operand in declared_names for operand in operands)
    )


def _negates(token: ElementTree.Element, tokens: Mapping[str | None, ElementTree.Element]) -> bool:
    """A `!` or `-` written by the user before its one operand. Before a number a `-` is the sign of that number."""
    text, operand = token.get("str"), token.get("astOperand1")
    return (
        text in NEGATIONS
        and token.get("macroName") is None
        and operand is not None
        and token.get("astOperand2") is None
        and (text != "-" or tokens.get(operand, UNTYPED).get("type") != "number")
    )


@dataclass(slots=True)
class _Reading:
    """What cppcheck found in a source, in every preprocessor configuration that it analyzed."""

    # The operators that the source spells where cppcheck has them, by their offset.
    sites: dict[int, OperatorSite] = field(default_factory=dict)
    # The operators that it spells elsewhere, by where cppcheck has them: what a macro expands to has the position
    # of its call, the arguments that the user wrote too. Each is its text, and whether it negates.
    moved: dict[tuple[int, int], set[tuple[str, bool]]] = field(default_factory=dict)
    # The lines that cppcheck has a token of.
    lines: set[int] = field(default_factory=set)


def _read_configuration(
    configuration: ElementTree.Element, main_file: str | None, index: LineIndex, reading: _Reading
) -> None:
    variables = configuration.iter("var")  # pragma: no mutate: no other element of a dump has a `nameToken`
    declared_names = frozenset(name for variable in variables if (name := variable.get("nameToken")) is not None)
    elements = configuration.iter("token")  # pragma: no mutate: no other element of a dump has operands
    tokens = {token.get("id"): token for token in elements}
    for token in tokens.values():
        if not _is_in_main_file(token, main_file):
            continue
        line, column = int(token.get("linenr", "0")), int(token.get("column", "0"))
        reading.lines.add(line)
        negates = _negates(token, tokens)
        if not negates and not (_is_an_operator(token, declared_names) and _compiles_when_replaced(token, tokens)):
            continue
        text = token.attrib["str"]
        site = index.site_at_byte_column(text, line, column, negates)
        if site is None:
            reading.moved.setdefault((line, column), set()).add((text, negates))
        else:
            reading.sites[site.offset] = site


def _read_dump(dump: str, index: LineIndex) -> _Reading:
    try:
        root = ElementTree.fromstring(dump)  # noqa: S314 - cppcheck wrote the dump; expat ignores external entities
    except ElementTree.ParseError as error:
        raise EngineError(f"cannot read the cppcheck dump: {error}") from error
    main_file = _main_file_name(root)
    reading = _Reading()
    for configuration in root.iter("dump"):
        _read_configuration(configuration, main_file, index, reading)
    return reading


def _in_arguments(
    code: Sequence[Token], index: LineIndex, reading: _Reading, by_lexer: Sequence[OperatorSite]
) -> Iterator[OperatorSite]:
    """The sites of the lexer in the arguments of a macro call, for the operators that cppcheck read in that call."""
    starts: dict[tuple[int, int | None], int] = {
        (token.line, token.column): position for position, token in enumerate(code)
    }
    for (line, byte_column), operators in reading.moved.items():
        name = starts.get((line, index.character_column(line, byte_column)))
        if name is None or not is_operator(code, name + 1, "("):
            continue
        closing = closing_bracket(code, name + 1)
        if closing is not None:
            arguments = range(code[name].offset, code[closing].offset)
            yield from (
                site for site in by_lexer if (site.text, site.negates) in operators and site.offset in arguments
            )


def _unexplored_lines(code: Sequence[Token], branches: Iterable[int], explored: Collection[int]) -> set[int]:
    """The lines of the code between two branch points of the preprocessor that cppcheck has no token of.

    The code before the first branch point and after the last one is such a part as well.
    """
    lines: set[int] = set()
    for start, end in pairwise(sorted({0, *branches, len(code)})):
        part = {token.line for token in code[start:end]}
        if part.isdisjoint(explored):
            lines |= part
    return lines


def sites_from_dump(dump: str, source: str) -> list[OperatorSite]:
    """The operator sites of every preprocessor configuration cppcheck analyzed, each site once.

    Those of the lexer stand in where cppcheck says nothing: in the arguments of a macro of the source, and in the
    preprocessor branches that it did not explore.
    """
    index = LineIndex(source)
    reading = _read_dump(dump, index)
    tokens = tokenize(source)
    code = compiled(tokens)
    by_lexer = lexer_engine.operator_sites(source)
    # A pointer or a reference to a type that a header declares is an operator for cppcheck, which reads no header.
    in_expressions = {site.offset for site in by_lexer}
    sites = {
        offset: site
        for offset, site in reading.sites.items()
        if site.text not in DECLARATORS or offset in in_expressions
    }
    unexplored = _unexplored_lines(code, branch_points(tokens), reading.lines)
    sites.update((site.offset, site) for site in by_lexer if site.line in unexplored)
    sites.update((site.offset, site) for site in _in_arguments(code, index, reading, by_lexer))
    return [sites[offset] for offset in sorted(sites)]


def operator_sites(source: str, preprocessing: Preprocessing | None = None) -> list[OperatorSite]:
    return sites_from_dump(run_dump(source, preprocessing), source)
