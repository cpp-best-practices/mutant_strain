"""The `tree-sitter` engine: operators of the binary, assignment and update expressions in a C++ parse tree.

C++ cannot be parsed without knowing which names are types and which are templates, and the parser does not know.
Where its tree shows that it guessed, the lexer engine is asked as well, which reads the same tokens by their layout:

- A token in an `ERROR` node is one the parser could not place. It is an operator if the lexer reads one there,
  which it can only where an operator starts: a loose name asks nothing.
- `a < b && c > -d` reads as the template `a` with the argument `b && c`, and `-d` as what is subtracted from it.
  The two brackets of template arguments that hold `&&` or `||` are operators if the lexer reads them so, and the
  operator after them is one only if the lexer agrees.
- A constructor after a macro reads as a bit-field, with the base it initializes as the width. An operator in the
  width of a bit-field is one only if the lexer agrees.

When the two readings differ elsewhere, the tree is taken.
"""

import functools
import importlib.util
from collections.abc import Iterator
from typing import Any

from . import NAME, lexer_engine
from .operator_sites import SOURCE_ENCODING, SOURCE_ERRORS, EngineError, LineIndex, OperatorSite
from .replacements import REPLACEMENTS

MODULES = ("tree_sitter", "tree_sitter_cpp")
MISSING = (
    f'the tree-sitter engine needs the tree-sitter and tree-sitter-cpp packages: pip install "{NAME}[tree-sitter]"'
)
OPERATOR_EXPRESSIONS = frozenset({"binary_expression", "assignment_expression", "update_expression"})
# What the operators the lexer engine reads start with, as the bytes of a token.
OPERATOR_STARTS = frozenset(operator[:1].encode() for operator in REPLACEMENTS)
# The condition of `#if X > 1` parses as an expression, but the preprocessor evaluates it, not the compiled code.
PREPROCESSOR_CONDITIONALS = frozenset({"preproc_if", "preproc_elif"})
LOGICAL_OPERATORS = frozenset({"&&", "||"})


def is_available() -> bool:
    return all(importlib.util.find_spec(module) is not None for module in MODULES)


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
    """The operator of a binary or assignment expression, or None for any other node."""
    return node.child_by_field_name("operator") if node.type in OPERATOR_EXPRESSIONS else None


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
        # Where the operators start that count only if the lexer reads an operator there as well.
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
        if operator is not None:
            self.operators.append(operator)
            # An expression that holds what the parser could not place may be no expression: the parameters of a
            # constructor are operands with an error in them when its class reads as a function.
            # Nothing stands before the `++` of `++count`.
            before = operator.prev_sibling
            if in_bit_field or node.has_error or (before is not None and _ends_with_logical_arguments(before)):
                self.doubted.add(operator.start_byte)
        if node.type == "ERROR":
            self.unplaced += [
                child for child in node.children if child.child_count == 0 and child.text[:1] in OPERATOR_STARTS
            ]
        if arguments is not None:
            self.unplaced += [arguments.children[0], arguments.children[-1]]


def _site(index: LineIndex, token: Any) -> OperatorSite | None:
    row, byte_column = token.start_point
    return index.site_at_byte_column(token.text.decode(SOURCE_ENCODING, SOURCE_ERRORS), row + 1, byte_column + 1)


def operator_sites(source: str) -> list[OperatorSite]:
    index = LineIndex(source)
    reading = _Reading(_parser().parse(source.encode(SOURCE_ENCODING, SOURCE_ERRORS)).root_node)
    asked = reading.doubted or reading.unplaced
    lexer = {site.offset: site for site in lexer_engine.operator_sites(source)} if asked else {}
    sites: dict[int, OperatorSite] = {}
    for token in reading.unplaced:
        site = _site(index, token)
        if site is not None and site.offset in lexer:
            sites[site.offset] = lexer[site.offset]
    for operator in reading.operators:
        site = _site(index, operator)
        if site is not None and (operator.start_byte not in reading.doubted or site.offset in lexer):
            sites[site.offset] = site
    return sorted(sites.values(), key=lambda site: site.offset)
