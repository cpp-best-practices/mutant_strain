"""Which `<<` and `>>` of a source write to a stream or read from one, so no engine takes them for shifts.

No engine knows the types of the operands, and `out >> "text"` does not compile. How the chain of shifts is used
tells the two apart in most sources:

- A string is an operand of the chain, or a character is after one of its shifts: `out << "total " << count << '.'`.
  A character before the first shift is a number that is shifted, as in `'a' << 8`.
- The chain is a statement of its own: `out << count;`. A shift changes neither of its operands, so a statement that
  only shifts does nothing.

A chain is what stands between two operators that bind less tightly than a shift, or between the brackets around
it. Where neither rule holds the token stays a shift: when it is stream output after all, as in `return out << count;`,
its mutant fails to compile, which costs a build and no result.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

from .lexer import CLOSING_BRACKETS, OPENING_BRACKETS, Token, TokenKind, is_operator

SHIFTS = frozenset({"<<", ">>"})
# The operators that bind less tightly than a shift, and the comma: each ends the chain before it.
LOOSER_OPERATORS = frozenset(
    {"<", ">", "<=", ">=", "<=>", "==", "!=", "&", "^", "|", "&&", "||", ",", "=", "+=", "-=", "*=", "/=", "%="}
    | {"&=", "|=", "^=", "<<=", ">>="}
)
# After these comes a value that is used, so what follows is not a statement of its own.
VALUE_KEYWORDS = frozenset({"case", "co_return", "co_yield", "return", "throw"})


@dataclass(slots=True)
class _Chain:
    """What was read of the operands between two operators that bind less tightly than a shift."""

    # The chain starts where a statement starts.
    starts_statement: bool = False
    # The `?` of conditional expressions that are still waiting for their `:`.
    conditions: int = 0
    # A string is an operand, or a character after a shift.
    literal: bool = False
    shifts: list[int] = field(default_factory=list)


class _Reading:
    def __init__(self, tokens: Sequence[Token], template_brackets: Collection[int]) -> None:
        self.tokens = tokens
        self.template_brackets = template_brackets
        self.chains = [_Chain(starts_statement=True)]
        self.streams: set[int] = set()

    def settle(self, chain: _Chain, ends_statement: bool = False) -> None:
        """Keeps the shifts of a chain that has ended, if they are stream operators."""
        if chain.literal or (chain.starts_statement and ends_statement):
            self.streams.update(chain.shifts)

    def read(self, index: int) -> None:
        token = self.tokens[index]
        chain = self.chains[-1]
        if token.kind is not TokenKind.OPERATOR:
            is_written = token.kind is TokenKind.CHAR and bool(chain.shifts)
            chain.literal = chain.literal or is_written or token.kind is TokenKind.STRING
            chain.starts_statement = chain.starts_statement and token.text not in VALUE_KEYWORDS
        elif index in self.template_brackets:
            # Template arguments are brackets of their own, and `>>` closes two lists of them.
            for bracket in token.text:
                if bracket == "<":
                    self.chains.append(_Chain())
                else:
                    self.close()
        elif token.text in OPENING_BRACKETS:
            self.chains.append(_Chain(starts_statement=token.text == "{"))
        elif token.text in CLOSING_BRACKETS:
            self.close()
        else:
            self.read_operator(index, token.text, chain)

    def close(self) -> None:
        """Ends what a bracket closes, which is an operand of the chain around it."""
        # A bracket that nothing opened closes nothing: one branch of the preprocessor may have opened it.
        if len(self.chains) > 1:
            self.settle(self.chains.pop())

    def follows_an_operand(self, index: int) -> bool:
        """Whether `tokens[index]` stands after an operand: a name, a literal or what a bracket closes.

        The `<` of template arguments counts as well: no chain has started after it that an operator could end.
        """
        before = index - 1
        if before in self.template_brackets:
            return True
        is_closed = is_operator(self.tokens, before, *CLOSING_BRACKETS)
        return before >= 0 and (self.tokens[before].kind is not TokenKind.OPERATOR or is_closed)

    def read_operator(self, index: int, text: str, chain: _Chain) -> None:
        if text in SHIFTS:
            chain.shifts.append(self.tokens[index].offset)
        elif text == ";":
            self.settle(chain, ends_statement=True)
            self.chains[-1] = _Chain(starts_statement=True)
        elif text == "?":
            self.settle(chain)
            self.chains[-1] = _Chain(conditions=chain.conditions + 1)
        elif text == ":":
            # The `:` of a conditional expression goes on with a value; any other one ends a label.
            self.settle(chain)
            self.chains[-1] = _Chain(starts_statement=chain.conditions == 0, conditions=max(0, chain.conditions - 1))
        elif text in LOOSER_OPERATORS and self.follows_an_operand(index):
            # Every other operator binds more tightly than a shift, or has no operand before it and is unary.
            self.settle(chain)
            self.chains[-1] = _Chain(conditions=chain.conditions)


def stream_operators(tokens: Sequence[Token], template_brackets: Collection[int] = ()) -> set[int]:
    """The offsets of the `<<` and `>>` among `tokens` that write to a stream or read from one.

    `tokens` are the compiled tokens of a source, and `template_brackets` the indices of those that enclose template
    arguments, which are part of an operand.
    """
    reading = _Reading(tokens, template_brackets)
    for index in range(len(tokens)):
        reading.read(index)
    # What is still open ends with the source.
    for chain in reading.chains:
        reading.settle(chain, ends_statement=True)
    return reading.streams
