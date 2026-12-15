"""The `lexer` engine: the operators that stand between two operands, each `++` and `--`, and the `!` and `-` that
negate an operand, found from the tokens alone.

It needs nothing installed and reads any source. It has no parse tree, so it tells an operator from a template
bracket or a declarator by the tokens around it, and by where it stands (`declarations`).
"""

from collections.abc import Iterator, Mapping, Sequence

from .declarations import declarator_indices
from .lexer import Token, TokenKind, branch_points, compiled, is_name, is_operator, nesting_change, tokenize
from .operator_sites import OperatorSite
from .replacements import NEGATIONS, REPLACEMENTS, STEPS

BINARY_ONLY = frozenset({"+", "-", "*", "/", "%", "&"})
# How many template argument lists each bracket opens, or with a minus closes.
BRACKET_DEPTH = {"<": 1, ">": -1, ">>": -2}
TEMPLATE_BRACKETS = frozenset(BRACKET_DEPTH)
# After these `<` opens template arguments, whatever they hold.
TEMPLATE_KEYWORDS = frozenset({"const_cast", "dynamic_cast", "reinterpret_cast", "static_cast", "template"})
# The operators that an operand can start with: a bracket, a unary operator, or the `::` of a global name.
OPERAND_STARTS = frozenset({"(", "[", "-", "+", "!", "~", "*", "&", "++", "--", "::"})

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


def _is_operand_end(token: Token) -> bool:
    if token.kind is TokenKind.IDENTIFIER:
        return token.text not in NON_OPERAND_KEYWORDS
    if token.kind is TokenKind.OPERATOR:
        return token.text in (")", "]")
    return token.kind is not TokenKind.COMMENT


def _ends_an_operand(tokens: Sequence[Token], index: int) -> bool:
    """Whether a binary operator can follow `tokens[index]`; after a cast to a pointer, `(T *)`, comes its operand.

    A `++` or `--` ends an operand when it follows one, as in `count++ + step`.
    """
    if is_operator(tokens, index, *STEPS):
        return index > 0 and _ends_an_operand(tokens, index - 1)
    is_pointer_cast = is_operator(tokens, index, ")") and is_operator(tokens, index - 1, "*")
    return _is_operand_end(tokens[index]) and not is_pointer_cast


def _closing_bracket(tokens: Sequence[Token], opening: int) -> int | None:
    depth = 0
    for index in range(opening, len(tokens)):
        token = tokens[index]
        if token.kind is TokenKind.OPERATOR and token.text not in TEMPLATE_ARGUMENT_TOKENS:
            return None
        if token.kind in (TokenKind.STRING, TokenKind.CHAR):
            return None
        depth += BRACKET_DEPTH.get(token.text, 0)
        if depth <= 0:
            return index
    return None


def _brackets_of_template_arguments(tokens: Sequence[Token], opening: int) -> list[int]:
    """The brackets of the template arguments that `tokens[opening]` opens, with those of the arguments in them.

    Other brackets hide what they hold, so `(a > b)` is a comparison. Arguments that do not close before their
    statement ends, or before a bracket around them closes, give the opening bracket alone.
    """
    found: list[int] = []
    depth = 0
    nesting = 0
    for index in range(opening, len(tokens)):
        token = tokens[index]
        nesting += nesting_change(token)
        if nesting < 0 or is_operator(tokens, index, ";"):
            break
        if nesting == 0 and token.kind is TokenKind.OPERATOR and token.text in TEMPLATE_BRACKETS:
            found.append(index)
            depth += BRACKET_DEPTH[token.text]
            if depth <= 0:
                return found
    return [opening]


def template_bracket_indices(tokens: Sequence[Token]) -> set[int]:
    brackets: set[int] = set()
    for index, token in enumerate(tokens):
        if token.text != "<" or index == 0 or index in brackets:
            continue
        previous = tokens[index - 1]
        if previous.kind is not TokenKind.IDENTIFIER or previous.text == "operator":
            continue
        if previous.text in TEMPLATE_KEYWORDS:
            brackets.update(_brackets_of_template_arguments(tokens, index))
            continue
        closing = _closing_bracket(tokens, index)
        if closing is not None:
            brackets.update(
                position for position in range(index, closing + 1) if tokens[position].text in TEMPLATE_BRACKETS
            )
    return brackets


def _sites(tokens: Sequence[Token], branches: Mapping[int, Sequence[str]]) -> Iterator[OperatorSite]:
    """The operators among `tokens`, the compiled tokens of a source, that have their operands."""
    template_brackets = frozenset(template_bracket_indices(tokens))
    not_operators = template_brackets | declarator_indices(tokens, template_brackets, branches)
    for index, token in enumerate(tokens):
        if token.kind is not TokenKind.OPERATOR:
            continue
        negates = token.text in NEGATIONS and _negates(tokens, index)
        if negates or (token.text in REPLACEMENTS and _is_replaced(tokens, index, not_operators)):
            yield OperatorSite(token.text, token.line, token.column, token.offset, negates)


def _negates(tokens: Sequence[Token], index: int) -> bool:
    """Whether the `!` or `-` in `tokens[index]` negates the operand after it: no operand ends before it.

    After `operator` it is the name of a function, and before a number a `-` is the sign of that number.
    """
    if index > 0 and (_ends_an_operand(tokens, index - 1) or is_name(tokens, index - 1, "operator")):
        return False
    if not _starts_operand(tokens, index + 1):
        return False
    return tokens[index].text != "-" or tokens[index + 1].kind is not TokenKind.NUMBER


def _is_replaced(tokens: Sequence[Token], index: int, not_operators: frozenset[int]) -> bool:
    """Whether the operator `tokens[index]`, which is no negation, is one of an expression."""
    # A `++` is no bracket and no declarator, wherever it stands.
    if tokens[index].text in STEPS:
        return _is_a_step(tokens, index)
    return index not in not_operators and _has_operands(tokens, index)


def _is_a_step(tokens: Sequence[Token], index: int) -> bool:
    """Whether the `++` or `--` in `tokens[index]` changes a value: after `operator` it is the name of a function."""
    return not is_name(tokens, index - 1, "operator")


def _has_operands(tokens: Sequence[Token], index: int) -> bool:
    """Whether the operator `tokens[index]` stands after what can end an operand and before what can start one."""
    if index == 0 or is_name(tokens, index - 1, *NON_OPERAND_KEYWORDS):
        return False
    if tokens[index].text in BINARY_ONLY and not _ends_an_operand(tokens, index - 1):
        return False
    # An operator that is an argument of its own, as in `CHECK_OP(a, b, <)`, is one a macro puts between operands.
    is_an_argument = is_operator(tokens, index - 1, "(") or is_operator(tokens, index - 1, ",")
    return is_an_argument or _starts_operand(tokens, index + 1)


def _starts_operand(tokens: Sequence[Token], index: int) -> bool:
    if index >= len(tokens):
        return False
    token = tokens[index]
    if token.kind is not TokenKind.OPERATOR or token.text in OPERAND_STARTS:
        return True
    # The dots of a fold expression, `(values && ...)`, stand for operands; those of `Type&&... values` declare a pack.
    return token.text == "..." and is_operator(tokens, index + 1, ")")


def operator_sites(source: str) -> list[OperatorSite]:
    tokens = tokenize(source)
    return list(_sites(compiled(tokens), branch_points(tokens)))
