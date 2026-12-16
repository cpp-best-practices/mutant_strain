"""The layout of a source: where `*`, `&` and `&&` declare, and where its functions and statements are.

The lexer engine does not take a `*` that declares a pointer for an operator, and the mutants of statements need to
know which braces hold statements, and what function they belong to.

The lexer knows no types: in `a * b` it cannot tell a product from the declaration of a pointer `b`. Where the tokens
stand tells them apart in most sources. A declaration starts with the name of its type, at the start of a statement,
of a parameter or of a condition, and nothing but names comes before its `*`. A product stands where a value is
expected: after `=` or `return`, between the parentheses of a call, in an initializer.

When the layout does not settle it the token stays an operator, as it was before this was looked at: its mutant then
fails to compile, which costs a build and no result. Taking an operator for a declarator would cost a mutant that
nothing reports as missing.
"""

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from .lexer import Token, TokenKind, is_identifier, is_name, is_operator

DECLARATORS = frozenset({"*", "&", "&&"})
# What a name declared in a statement or in a condition is followed by; a `(` after it would make it a call.
AFTER_A_DECLARED_NAME = frozenset({"=", ";", "{", ":"})
QUALIFIERS = frozenset({"const", "volatile"})
# After these comes a value, never the type of a declaration.
VALUE_KEYWORDS = frozenset(
    {"case", "co_return", "co_yield", "requires", "return", "static_assert", "throw", "_Static_assert"}
)
# Their parentheses hold a value or a type, and a declaration can go on after them.
VALUE_PARENTHESES = frozenset({"alignas", "decltype", "noexcept"})
CONTROL_KEYWORDS = frozenset({"for", "if", "switch", "while"})
SCOPE_KEYWORDS = frozenset({"class", "namespace", "struct", "union"})
ACCESS_SPECIFIERS = frozenset({"private", "protected", "public"})
# The keywords that a block of statements follows; the parentheses of a function, of a lambda or of a condition are
# the other thing it follows.
BEFORE_A_BLOCK = frozenset({"do", "else", "try"})
# What a block follows among statements: the end of the statement before it, or a label.
BEFORE_A_BLOCK_OF_ITS_OWN = frozenset({";", "{", "}", ":"})
TEMPLATE_END = frozenset({">", ">>"})


class Scope(enum.Enum):
    """What the tokens between a pair of brackets are."""

    # The file, a namespace or a class: declarations.
    DECLARATIONS = enum.auto()
    # The body of a function, and each block in it.
    STATEMENTS = enum.auto()
    # The parameters of a function that is declared.
    PARAMETERS = enum.auto()
    # The parentheses of `if`, `for`, `while` and `switch`, which can declare a name.
    CONDITION = enum.auto()
    # Everything else, where nothing is declared: arguments, initializers, subscripts, template arguments.
    VALUES = enum.auto()


class BlockKind(enum.Enum):
    """What braces that hold statements are."""

    # The body of a function: the declaration of the function comes before it.
    FUNCTION = enum.auto()
    # The body of a lambda with parameters.
    LAMBDA = enum.auto()
    # A block among statements, also that of a condition or a loop.
    BLOCK = enum.auto()


@dataclass(slots=True)
class Block:
    """Braces that hold statements."""

    kind: BlockKind
    # For the body of a function: where its declaration starts, and where its parameters open.
    declaration: int | None
    parameters: int | None
    # Where the braces close, once they do.
    closing: int | None = None


@dataclass(frozen=True, slots=True)
class Statement:
    """A statement among those of a block: its first token and its last, which is a `;` or a `}`."""

    start: int
    end: int
    # Where the block that holds it opens.
    block: int


@dataclass(slots=True)
class _Group:
    """An open pair of brackets, and what has been read of the declaration or statement that it holds last."""

    scope: Scope
    # The brackets are those of template arguments, which a `>` closes.
    template_arguments: bool = False
    # Something other than a name was read, so a `*` no longer declares.
    computing: bool = False
    # Parentheses were opened: those of a function, when a `{` follows.
    called: bool = False
    initialized: bool = False
    # A namespace or a class is named, or the language of a linkage block.
    scoped: bool = False
    # `const` or `volatile` was read: a type is being named, whatever the brackets hold otherwise.
    qualified: bool = False
    # The brackets are those of the captures of a lambda, not those of a subscript.
    captures: bool = False
    # The `:` after the parameters of a constructor was read: the initializers of its members follow.
    members: bool = False
    # Where the brackets open, -1 for the file.
    opening: int = -1
    # The first token of the declaration or statement that the group holds last, once one is read.
    start: int | None = None
    # The last parentheses that opened as the parameters of the function that the group declares.
    parameters: int | None = None


def _declares_a_name(tokens: Sequence[Token], index: int) -> bool:
    """Whether the declarator `tokens[index]` is followed by a name and then by what ends a declared name."""
    position = index + 1
    while is_operator(tokens, position, *DECLARATORS) or is_name(tokens, position, *QUALIFIERS):
        position += 1
    return is_identifier(tokens, position) and is_operator(tokens, position + 1, *AFTER_A_DECLARED_NAME)


class _Layout:
    """Reads the tokens of a source in their order and keeps the declarators it finds."""

    def __init__(self, tokens: Sequence[Token], template_brackets: frozenset[int]) -> None:
        self.tokens = tokens
        self.template_brackets = template_brackets
        self.groups = [_Group(Scope.DECLARATIONS)]
        # For each choice of the preprocessor that is still open, the groups that were open when it started.
        self.choices: list[list[_Group]] = []
        self.declarators: set[int] = set()
        # Where the captures of a lambda end: the parentheses after them hold its parameters.
        self.capture_ends: set[int] = set()
        # Where the parameters of a lambda end: braces after them hold its body.
        self.lambda_parameter_ends: set[int] = set()
        self.blocks: dict[int, Block] = {}
        self.statements: list[Statement] = []

    def choose(self, point: str) -> None:
        """Every branch of a choice starts with the groups that were open before the choice."""
        if point == "if":
            self.choices.append([replace(group) for group in self.groups])
        elif self.choices and point == "else":
            self.groups = [replace(group) for group in self.choices[-1]]
        elif self.choices:
            self.choices.pop()

    def read(self, index: int) -> None:
        token = self.tokens[index]
        group = self.groups[-1]
        if group.start is None:
            group.start = index
        if token.kind is TokenKind.IDENTIFIER:
            self.read_name(token.text, group)
        elif token.kind is not TokenKind.OPERATOR:
            self.read_literal(index, group)
        elif is_name(self.tokens, index - 1, "operator") and token.text not in ("(", "["):
            # The symbol of an operator function is part of its name. The brackets of `operator()` and of
            # `operator[]` hold nothing, and open and close as any others do.
            pass
        elif index in self.template_brackets:
            self.read_template_bracket(token.text)
        else:
            self.read_operator(index, token.text, group)

    def start_again(self) -> None:
        """The declaration or statement that the innermost group holds ended: nothing is read of the next one."""
        group = self.groups[-1]
        self.groups[-1] = _Group(group.scope, group.template_arguments, opening=group.opening)

    def end_statement(self, index: int) -> None:
        """The statement that the innermost group holds ends with `tokens[index]`, when the group holds statements."""
        group = self.groups[-1]
        if group.scope is Scope.STATEMENTS and group.start is not None:
            self.statements.append(Statement(group.start, index, group.opening))

    def read_name(self, name: str, group: _Group) -> None:
        if name in VALUE_KEYWORDS:
            group.computing = True
        elif name in QUALIFIERS:
            # No value starts with a qualifier, so a type does, even after a value among the arguments of a call.
            group.computing = False  # pragma: no mutate: None, the mutant no test can tell apart, is as false
            group.qualified = True
        elif name in SCOPE_KEYWORDS:
            # What was read before the keyword says nothing of the braces after it: parentheses before it are those
            # of a macro, not of a function that the braces could belong to.
            self.start_again()
            self.groups[-1].scoped = True

    def read_literal(self, index: int, group: _Group) -> None:
        if self.tokens[index].kind is TokenKind.STRING and is_name(self.tokens, index - 1, "extern"):
            group.scoped = True
        else:
            group.computing = True

    def read_template_bracket(self, text: str) -> None:
        if text == "<":
            self.groups.append(_Group(Scope.VALUES, template_arguments=True))
        else:
            # `>>` closes two lists of template arguments.
            for _ in text:
                if self.groups[-1].template_arguments:
                    self.groups.pop()

    def close_template_arguments(self) -> None:
        """Closes the template argument lists that are still open when a bracket around them closes."""
        while self.groups[-1].template_arguments:
            self.groups.pop()

    def read_operator(self, index: int, text: str, group: _Group) -> None:
        if text in ("(", "[", "{"):
            self.open(index, text, group)
        elif text in (")", "]", "}"):
            self.close(index, text)
        elif text in DECLARATORS:
            if not group.computing and self.declares(index, group):
                self.declarators.add(index)
        elif text != "::":
            self.read_separator(index, text)

    def declares(self, index: int, group: _Group) -> bool:
        if group.scope in (Scope.DECLARATIONS, Scope.PARAMETERS) or group.qualified:
            return True
        return group.scope is not Scope.VALUES and _declares_a_name(self.tokens, index)

    def read_separator(self, index: int, text: str) -> None:
        """Whatever is neither a name nor a bracket nor a declarator: it ends a declaration, or the chance of one."""
        if text == ";":
            # Template arguments hold no statement: those whose `>` was not found end here.
            self.close_template_arguments()
        group = self.groups[-1]
        if text == ";" and group.scope in (Scope.DECLARATIONS, Scope.STATEMENTS):
            self.end_statement(index)
            self.start_again()
        elif self.ends_a_label(index, text, group):
            # The statement after a label starts after its `:`.
            group.start = None
        elif text == "," and group.scope is Scope.PARAMETERS:
            self.start_again()
        elif text == ":" and group.scope is Scope.DECLARATIONS and is_name(self.tokens, index - 1, *ACCESS_SPECIFIERS):
            self.start_again()
        else:
            group.computing = True
            group.initialized = group.initialized or text == "="
            group.members = group.members or (text == ":" and group.scope is Scope.DECLARATIONS and group.called)

    def ends_a_label(self, index: int, text: str, group: _Group) -> bool:
        """Whether `text` in `tokens[index]` is the `:` that ends a label: a `case`, or a name alone, as `default`."""
        if text != ":" or group.scope is not Scope.STATEMENTS:
            return False
        # `read` gave the group the start of its statement, at the latest the `:`.
        start = group.start or index
        if is_name(self.tokens, start, "case"):
            return True
        return start == index - 1 and is_identifier(self.tokens, start)

    def open(self, index: int, text: str, group: _Group) -> None:
        if text == "{":
            scope = self.scope_of_braces(index - 1, group)
            if scope is Scope.STATEMENTS:
                self.blocks[index] = self.block_of(index, group)
        elif text == "(":
            scope = self.scope_of_parentheses(index - 1, group)
            group.called = True
            if scope is Scope.PARAMETERS and group.scope is Scope.DECLARATIONS:
                # The last, as those of an attribute or of a macro before the type read as parameters too.
                group.parameters = index
        else:
            scope = Scope.VALUES
        self.groups.append(_Group(scope, captures=text == "[" and not self.ends_an_operand(index - 1), opening=index))

    def block_of(self, index: int, group: _Group) -> Block:
        """What the braces that open at `tokens[index]` and hold statements are."""
        if index - 1 in self.lambda_parameter_ends:
            return Block(BlockKind.LAMBDA, None, None)
        if group.scope is Scope.DECLARATIONS:
            return Block(BlockKind.FUNCTION, group.start, group.parameters)
        return Block(BlockKind.BLOCK, None, None)

    def ends_an_operand(self, index: int) -> bool:
        """Whether `tokens[index]` ends what a subscript can follow: a name, a call or another subscript."""
        if is_operator(self.tokens, index, ")", "]"):
            return True
        return is_identifier(self.tokens, index) and not is_name(self.tokens, index, *VALUE_KEYWORDS)

    def scope_of_parentheses(self, before: int, group: _Group) -> Scope:
        """What the parentheses hold that open after `tokens[before]`."""
        if is_name(self.tokens, before, *CONTROL_KEYWORDS):
            return Scope.CONDITION
        if is_name(self.tokens, before, "catch") or before in self.capture_ends:
            return Scope.PARAMETERS
        declares = group.scope in (Scope.DECLARATIONS, Scope.PARAMETERS) and not group.computing
        return Scope.PARAMETERS if declares and not is_name(self.tokens, before, *VALUE_PARENTHESES) else Scope.VALUES

    def scope_of_braces(self, before: int, group: _Group) -> Scope:
        """What the braces hold that open after `tokens[before]`."""
        after_a_name = not group.called or is_operator(self.tokens, before, *TEMPLATE_END)
        if group.scoped and not group.initialized and after_a_name:
            # A class, also one that a function body defines.
            return Scope.DECLARATIONS
        if group.scope is not Scope.DECLARATIONS:
            return Scope.STATEMENTS if self.opens_a_block(before, group) else Scope.VALUES
        if group.members and not is_operator(self.tokens, before, ")", "}"):
            # The braces after the name of a member hold its value; the body follows the last initializer.
            return Scope.VALUES
        return Scope.STATEMENTS if group.called and not group.initialized else Scope.VALUES

    def opens_a_block(self, before: int, group: _Group) -> bool:
        if is_operator(self.tokens, before, ")") or is_name(self.tokens, before, *BEFORE_A_BLOCK):
            return True
        return group.scope is Scope.STATEMENTS and is_operator(self.tokens, before, *BEFORE_A_BLOCK_OF_ITS_OWN)

    def close(self, index: int, text: str) -> None:
        self.close_template_arguments()
        if len(self.groups) == 1:
            return
        closed = self.groups.pop()
        if closed.captures:
            self.capture_ends.add(index)
        if closed.scope is Scope.PARAMETERS and closed.opening - 1 in self.capture_ends:
            self.lambda_parameter_ends.add(index)
        if closed.opening in self.blocks:
            self.blocks[closed.opening].closing = index
        if closed.scope is Scope.CONDITION:
            # The statement that the condition governs starts here: a `*` at its start dereferences.
            self.start_again()
            self.declarators.add(index + 1)
        elif text == "}" and closed.scope in (Scope.DECLARATIONS, Scope.STATEMENTS):
            body = self.blocks.get(closed.opening)
            if body is not None and body.kind is BlockKind.LAMBDA:
                # A lambda is part of the statement that it is written in, which goes on after it.
                start = self.groups[-1].start
                self.start_again()
                self.groups[-1].start = start
            else:
                self.end_statement(index)
                self.start_again()


@dataclass(frozen=True, slots=True)
class Layout:
    """What the layout of a source shows, by the indices of its compiled tokens."""

    # The tokens that are no binary operators: those that declare a pointer or a reference.
    declarators: frozenset[int]
    # The braces that hold statements, by where they open.
    blocks: Mapping[int, Block]
    # The statements in them, in their order.
    statements: Sequence[Statement]


def read_layout(
    tokens: Sequence[Token], template_brackets: frozenset[int], branch_points: Mapping[int, Sequence[str]]
) -> Layout:
    """The layout of a source.

    `tokens` are the compiled tokens of a source, `template_brackets` the indices of those that enclose template
    arguments, and `branch_points` what `lexer.branch_points` found before each of them.
    """
    layout = _Layout(tokens, template_brackets)
    for index in range(len(tokens)):
        for point in branch_points.get(index, ()):
            layout.choose(point)
        layout.read(index)
    return Layout(frozenset(layout.declarators), layout.blocks, layout.statements)


def declarator_indices(
    tokens: Sequence[Token], template_brackets: frozenset[int], branch_points: Mapping[int, Sequence[str]]
) -> frozenset[int]:
    """The indices of the tokens that the layout of the source shows not to be binary operators."""
    return read_layout(tokens, template_brackets, branch_points).declarators
