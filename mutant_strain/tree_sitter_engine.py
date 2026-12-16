"""The `tree-sitter` engine: operators of the binary, assignment, update and unary expressions in a C++ parse tree.

C++ cannot be parsed without knowing which names are types and which are templates, and the parser does not know.
Where its tree shows that it guessed, the lexer engine is asked as well, which reads the same tokens by their layout:

- A token in an `ERROR` node is one the parser could not place. It is an operator if the lexer reads one there,
  which it can only where an operator starts: a loose name asks nothing.
- `a < b && c > -d` reads as the template `a` with the argument `b && c`, and `-d` as what is subtracted from it.
  The two brackets of template arguments that hold `&&` or `||` are operators if the lexer reads them so, and the
  operator after them is what the lexer reads there: a negation, here.
- A constructor after a macro reads as a bit-field, with the base it initializes as the width. An operator in the
  width of a bit-field is what the lexer reads there.

When the two readings differ elsewhere, the tree is taken.
"""

import functools
import importlib.util
from collections.abc import Collection, Iterator
from typing import Any

from . import NAME, lexer_engine
from .operator_sites import SOURCE_ENCODING, SOURCE_ERRORS, EngineError, LineIndex, OperatorSite, Preprocessing
from .replacements import NEGATIONS, REPLACEMENTS

MODULES = ("tree_sitter", "tree_sitter_cpp")
MISSING = (
    f'the tree-sitter engine needs the tree-sitter and tree-sitter-cpp packages: pip install "{NAME}[tree-sitter]"'
)
# An expression with an operator before its one operand.
UNARY = "unary_expression"
OPERATOR_EXPRESSIONS = frozenset({"binary_expression", "assignment_expression", "update_expression", UNARY})
# What the operators the lexer engine reads start with, as the bytes of a token.
OPERATOR_STARTS = frozenset(operator[:1].encode() for operator in REPLACEMENTS)
# The condition of `#if X > 1` parses as an expression, but the preprocessor evaluates it, not the compiled code.
PREPROCESSOR_CONDITIONALS = frozenset({"preproc_if", "preproc_elif"})
LOGICAL_OPERATORS = frozenset({"&&", "||"})


def unavailable() -> str | None:
    """`MISSING` when a package that the engine needs is not installed."""
    return None if all(importlib.util.find_spec(module) is not None for module in MODULES) else MISSING


@functools.cache
def _parser() -> Any:
    try:
        import tree_sitter
        import tree_sitter_cpp
    except ImportError as error:
        raise EngineError(MISSING) from error
    return tree_sitter.Parser(tree_sitter.Language(tree_sitter_cpp.language()))


def _compiled_children(node: Any) -> Iterator[Any]:
    for index, child in enumerate(node.children):
        if node.type not in PREPROCESSOR_CONDITIONALS or node.field_name_for_child(index) != "condition":
            yield child


def _operator_of(node: Any) -> Any:
    """The operator of an expression that has one to replace, or None for any other node."""
    return node.child_by_field_name("operator") if node.type in OPERATOR_EXPRESSIONS else None


def _negates(node: Any, operator: Any) -> bool:
    """Whether `operator` negates the one operand of `node`: `+`, `~` and `not` do not.

    A `-` with a blank and a number after it is the sign of that number: `-1` is one token, and `- 1` means the same.
    """
    if operator.type not in NEGATIONS:
        return False
    operand: str = node.child_by_field_name("argument").type
    return operator.type != "-" or operand != "number_literal"


def _logical_arguments(node: Any) -> Any:
    """The template arguments of `node`, if it is a template name in an expression and one of them is `&&` or `||`."""
    if node.type != "template_function":
        return None
    arguments = node.child_by_field_name("arguments")
    operators = [_operator_of(argument) for argument in arguments.children]
    return (
        arguments
        if any(operator is not None and operator.type in LOGICAL_OPERATORS for operator in operators)
        else None
    )


def _ends_with_logical_arguments(node: Any) -> bool:
    """Whether the last token of `node` closes template arguments of which one is `&&` or `||`."""
    while node.child_count:
        node = node.children[-1]
    return _logical_arguments(node.parent.parent) is not None


class _Reading:
    """What the tree says of a source: its operators, which of them are in doubt, and the tokens it could not place."""

    def __init__(self, root: Any) -> None:
        self.operators: list[Any] = []
        # Where the operators start that negate the operand after them.
        self.negations: set[int] = set()
        # Where the operators start that are what the lexer reads there, if it reads an operator.
        self.doubted: set[int] = set()
        # The tokens that are operators if the lexer reads one there.
        self.unplaced: list[Any] = []
        pending = [(root, False)]
        while pending:
            node, in_bit_field = pending.pop()
            in_bit_field = in_bit_field or node.type == "bitfield_clause"
            self.read(node, in_bit_field)
            pending.extend((child, in_bit_field) for child in _compiled_children(node))

    def read(self, node: Any, in_bit_field: bool) -> None:
        operator, arguments = _operator_of(node), _logical_arguments(node)
        if operator is not None and (node.type != UNARY or _negates(node, operator)):
            self.operators.append(operator)
            if node.type == UNARY:
                self.negations.add(operator.start_byte)
            # An expression that holds what the parser could not place may be no expression: the parameters of a
            # constructor are operands with an error in them when its class reads as a function.
            # Nothing stands before the `++` of `++count` or the `!` of `!ok`.
            before = operator.prev_sibling
            if in_bit_field or node.has_error or (before is not None and _ends_with_logical_arguments(before)):
                self.doubted.add(operator.start_byte)
        if node.type == "ERROR":
            self.unplaced += [
                child for child in node.children if child.child_count == 0 and child.text[:1] in OPERATOR_STARTS
            ]
        if arguments is not None:
            self.unplaced += [arguments.children[0], arguments.children[-1]]


def _site(index: LineIndex, token: Any, negations: Collection[int]) -> OperatorSite | None:
    """Where the source has `token`, which negates if it starts at one of `negations`."""
    row, byte_column = token.start_point
    text = token.text.decode(SOURCE_ENCODING, SOURCE_ERRORS)
    return index.site_at_byte_column(text, row + 1, byte_column + 1, token.start_byte in negations)


def operator_sites(source: str, preprocessing: Preprocessing | None = None) -> list[OperatorSite]:
    """The operators of `source` as the grammar reads it: as written, so `preprocessing` changes nothing."""
    del preprocessing
    index = LineIndex(source)
    reading = _Reading(_parser().parse(source.encode(SOURCE_ENCODING, SOURCE_ERRORS)).root_node)
    asked = reading.doubted or reading.unplaced
    lexer = {site.offset: site for site in lexer_engine.operator_sites(source)} if asked else {}
    sites: dict[int, OperatorSite] = {}
    for token in reading.unplaced:
        site = _site(index, token, reading.negations)
        if site is not None and site.offset in lexer:
            sites[site.offset] = lexer[site.offset]
    for operator in reading.operators:
        site = _site(index, operator, reading.negations)
        if site is not None and operator.start_byte in reading.doubted:
            site = lexer.get(site.offset)
        if site is not None:
            sites[site.offset] = site
    return sorted(sites.values(), key=lambda site: site.offset)
