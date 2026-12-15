"""The `cppcheck` engine: binary operators from the abstract syntax tree in cppcheck's `--dump` output.

cppcheck reads a source alone, without the headers of the project, so it is the only engine that knows types and
it knows only those of the standard library and of the source itself. Its types rule out an operator whose
replacement cannot compile. Where a type is unknown `Type* name` is a product for it, so the lexer is asked whether
a `*`, `&` or `&&` stands where a declarator does.
"""

import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

from . import NAME, lexer_engine
from .declarations import DECLARATORS
from .operator_sites import SOURCE_ENCODING, SOURCE_ERRORS, EngineError, LineIndex, OperatorSite
from .replacements import REPLACEMENTS

CPPCHECK = "cppcheck"
MISSING = "the cppcheck engine needs cppcheck on PATH"
SOURCE_NAME = "source.cpp"
DUMP_SUFFIX = ".dump"
MAIN_FILE_INDEX = "0"
# One line per message on stderr: cppcheck still exits 0 and writes a dump when it cannot parse a configuration,
# but leaves that configuration out of the dump, so only these messages tell a failed parse from a file without operators.
FIELD_SEPARATOR = "\t"
MESSAGE_TEMPLATE = FIELD_SEPARATOR.join(("{line}", "{id}", "{message}"))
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


def is_available() -> bool:
    return shutil.which(CPPCHECK) is not None


def cppcheck_command(path: Path) -> list[str]:
    return [CPPCHECK, "--dump", "--quiet", "--language=c++", f"--template={MESSAGE_TEMPLATE}", str(path)]


def parse_failures(stderr: str) -> list[str]:
    """cppcheck's reasons for giving up on a configuration, among the messages in `stderr`."""
    failures: list[str] = []
    for message in stderr.splitlines():
        fields = message.split(FIELD_SEPARATOR, 2)
        if len(fields) == 3 and fields[1] in PARSE_FAILURE_IDS:
            line, failure_id, text = fields
            failures.append(f"line {line}: {text} [{failure_id}]")
    return failures


def run_dump(source: str) -> str:
    """cppcheck's dump of `source`, analyzed alone in a scratch folder so the project is never touched."""
    with tempfile.TemporaryDirectory(prefix=f"{NAME}-cppcheck-") as directory:
        path = Path(directory) / SOURCE_NAME
        path.write_bytes(source.encode(SOURCE_ENCODING, SOURCE_ERRORS))
        try:
            result = subprocess.run(cppcheck_command(path), capture_output=True, text=True, check=False)
        except OSError as error:
            raise EngineError(f"{MISSING}: {error}") from error
        dump = path.with_name(path.name + DUMP_SUFFIX)
        if not dump.is_file():
            raise EngineError(f"cppcheck wrote no dump (exit code {result.returncode}): {result.stderr.strip()}")
        failures = parse_failures(result.stderr)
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
    operands = [tokens.get(token.get(key), UNTYPED) for key in ("astOperand1", "astOperand2")]
    operator = token.get("str")
    if operator == "-" and _subtracts_positions(token, operands):
        return False
    # A string is the container with a `+`, and no container has a `-`.
    return operator not in ARITHMETIC or all(operand.get(TYPE) != "container" for operand in operands)


def _is_binary_operator(token: ElementTree.Element, declared_names: frozenset[str]) -> bool:
    """An operator that can be replaced, written by the user (not by a macro) with two operands.

    Neither operand is a name being declared, like `p` in `T *p`.
    """
    operands = (token.get("astOperand1"), token.get("astOperand2"))
    return (
        token.get("str") in REPLACEMENTS
        and token.get("macroName") is None
        and all(operand is not None for operand in operands)
        and not any(operand in declared_names for operand in operands)
    )


def _configuration_sites(
    configuration: ElementTree.Element, main_file: str | None, index: LineIndex
) -> Iterator[OperatorSite]:
    variables = configuration.iter("var")  # pragma: no mutate: no other element of a dump has a `nameToken`
    declared_names = frozenset(name for variable in variables if (name := variable.get("nameToken")) is not None)
    elements = configuration.iter("token")  # pragma: no mutate: no other element of a dump has operands
    tokens = {token.get("id"): token for token in elements}
    for token in tokens.values():
        if not _is_in_main_file(token, main_file) or not _is_binary_operator(token, declared_names):
            continue
        if not _compiles_when_replaced(token, tokens):
            continue
        line, column = int(token.get("linenr", "0")), int(token.get("column", "0"))
        site = index.site_at_byte_column(token.attrib["str"], line, column)
        if site is not None:
            yield site


def sites_from_dump(dump: str, source: str) -> list[OperatorSite]:
    """The operator sites of every preprocessor configuration cppcheck analyzed, each site once."""
    index = LineIndex(source)
    try:
        root = ElementTree.fromstring(dump)  # noqa: S314 - cppcheck wrote the dump; expat ignores external entities
    except ElementTree.ParseError as error:
        raise EngineError(f"cannot read the cppcheck dump: {error}") from error
    main_file = _main_file_name(root)
    sites = {
        site.offset: site
        for configuration in root.iter("dump")
        for site in _configuration_sites(configuration, main_file, index)
    }
    # A pointer or a reference to a type that a header declares is an operator for cppcheck, which reads no header.
    in_expressions = {site.offset for site in lexer_engine.operator_sites(source)}
    return [site for offset, site in sorted(sites.items()) if site.text not in DECLARATORS or offset in in_expressions]


def operator_sites(source: str) -> list[OperatorSite]:
    return sites_from_dump(run_dump(source), source)
