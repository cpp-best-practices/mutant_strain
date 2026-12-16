"""The mutants of statements: a returned value replaced, a statement skipped, the body of a function left at once.

They are found from the tokens of a source and the layout that `declarations` reads from them, the same for every
engine. A mutant changes one line, so a returned value or a statement that goes on over more lines has none.
"""

import enum
import fnmatch
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from .declarations import Block, BlockKind, Layout, Statement, read_layout
from .lexer import Token, TokenKind, branch_points, compiled, is_identifier, is_name, is_operator
from .lexer import nesting_change, tokenize
from .lexer_engine import template_bracket_indices
from .replacements import STATEMENT_CLASSES

RETURN_VALUES, STATEMENT_DELETION = STATEMENT_CLASSES
# What the `{` of a body that is left at once is replaced by. The rest of the body stays, so that every parameter is
# still used.
LEFT_AT_ONCE = "{ return;"
# The null pointers that replace a returned pointer, in C++ and in C.
NULL_POINTER, NULL_POINTER_IN_C = "nullptr", "(void *)0"

# The words of a type that is a number, as the last word of the type that a function returns.
NUMBER_WORDS = frozenset(
    {
        "char", "short", "int", "long", "signed", "unsigned", "float", "double",
        "wchar_t", "char8_t", "char16_t", "char32_t",
        "size_t", "ssize_t", "ptrdiff_t", "intptr_t", "uintptr_t", "intmax_t", "uintmax_t",
        "int8_t", "int16_t", "int32_t", "int64_t", "uint8_t", "uint16_t", "uint32_t", "uint64_t",
    }
)  # fmt: skip
TRUTH_WORDS = frozenset({"bool", "_Bool"})
# What can stand after the type that a function returns, and before its name: qualifiers and specifiers.
NOT_A_TYPE = frozenset(
    {"const", "volatile", "inline", "static", "constexpr", "consteval", "virtual", "explicit", "friend", "extern"}
)
# What a null pointer is written as: a returned null pointer has no other null to be replaced by.
NULL_POINTERS = frozenset({"nullptr", "NULL", "0"})
# A name in capitals before the name of a function is a macro, such as `ZEXPORT` or `FMT_API`, and no type.
MACRO = re.compile(r"[A-Z][A-Z0-9_]+|__\w+")
# The statements that these start are no call and no assignment, or have a mutant of their own.
NOT_DELETED = frozenset(
    {
        "asm", "auto", "bool", "break", "case", "catch", "char", "char8_t", "char16_t", "char32_t", "class",
        "co_return", "co_yield", "const", "constexpr", "continue", "default", "delete", "do", "double", "else",
        "enum", "extern", "float", "for", "goto", "if", "int", "long", "namespace", "new", "register", "return",
        "short", "signed", "static", "static_assert", "struct", "switch", "template", "thread_local", "throw",
        "try", "typedef", "typename", "union", "unsigned", "using", "void", "volatile", "wchar_t", "while",
        "_Static_assert", "__asm__",
    }
)  # fmt: skip
# What a statement of its own follows: the end of the statement before it, the start of its block, or a label.
BEFORE_A_STATEMENT = frozenset({";", "{", "}", ":"})
STEPS = frozenset({"++", "--"})
ASSIGNMENTS = frozenset({"=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="})


class Returned(enum.Enum):
    """What the tokens of a declaration show of the type that a function returns."""

    TRUTH = enum.auto()
    NUMBER = enum.auto()
    POINTER = enum.auto()
    NOTHING = enum.auto()


@dataclass(frozen=True, slots=True)
class StatementSite:
    """A mutant of a statement: the text that it replaces, where that is, and what replaces it."""

    operator: str
    original: str
    replacement: str
    line: int
    column: int
    offset: int
    # The line whose execution reaches the mutant. A compiler counts the start of a function on the line of its name.
    reached: int


def short_replacement(replacement: str) -> str:
    """What replaces a statement or a returned value, in no more characters than an operator and its replacement."""
    if replacement == LEFT_AT_ONCE:
        return "return;"
    if replacement.startswith("if ("):
        return "skipped"
    if replacement.startswith("!("):
        return "!(…)"
    if replacement.endswith(") == 0"):
        return "… == 0"
    if replacement.startswith("((void)("):
        return "nullptr" if replacement.endswith(f", {NULL_POINTER})") else "NULL"
    return replacement


def is_c_source(file: str) -> bool:
    """Whether `file` is a source in C, by its name: a header is taken for C++."""
    return file.endswith(".c")


def statement_sites(source: str, c_language: bool, assertions: Sequence[str]) -> list[StatementSite]:
    """The mutants of the statements of `source`, in their order.

    `c_language` says that the source is C, which has no `nullptr` and no `false`. The calls of names matching one
    of `assertions` are not skipped: a test detects that only by failing the assertion.
    """
    tokens = tokenize(source)
    code = compiled(tokens)
    template_brackets = frozenset(template_bracket_indices(code))
    layout = read_layout(code, template_brackets, branch_points(tokens))
    reading = _Reading(source, code, layout, template_brackets, c_language, assertions)
    sites = [*reading.returns(), *reading.deletions(), *reading.bodies()]
    return sorted(sites, key=lambda site: site.offset)


class _Reading:
    def __init__(
        self,
        source: str,
        code: Sequence[Token],
        layout: Layout,
        template_brackets: frozenset[int],
        c_language: bool,
        assertions: Sequence[str],
    ) -> None:
        self.source = source
        self.code = code
        self.layout = layout
        self.template_brackets = template_brackets
        self.c_language = c_language
        self.assertions = assertions
        openings = _template_openings(code, template_brackets)
        # The declarations of the functions whose bodies the layout holds, by where their bodies open.
        self.declarations = {
            opening: declaration
            for opening, block in layout.blocks.items()
            if (declaration := _declaration(code, block, openings)) is not None
        }
        # For each block in the body of a function, and in no lambda in it, where that body opens.
        self.functions = {block: owner for block, owner in _owners(layout).items() if owner in self.declarations}

    def text(self, first: int, last: int) -> str:
        """The text of the source from `code[first]` to `code[last]`, with what stands between them."""
        start, end = self.code[first], self.code[last]
        return self.source[start.offset : end.offset + len(end.text)]

    def site(self, operator: str, first: int, last: int, replacement: str, reached: int | None = None) -> StatementSite:
        """The site that replaces `code[first]` to `code[last]` with `replacement`."""
        start = self.code[first]
        return StatementSite(
            operator,
            self.text(first, last),
            replacement,
            start.line,
            start.column,
            start.offset,
            start.line if reached is None else reached,
        )

    def returns(self) -> Iterator[StatementSite]:
        for statement in self.layout.statements:
            keyword = statement.start + is_name(self.code, statement.start, "else")
            first, last = keyword + 1, statement.end - 1
            if not is_name(self.code, keyword, "return") or first > last or not self.on_one_line(first, last):
                continue
            body = self.functions.get(statement.block)
            if body is None:
                continue
            replacement = self.replacement(_returned(self.code, self.declarations[body], body), first, last)
            if replacement is not None:
                yield self.site(RETURN_VALUES, first, last, replacement)

    def replacement(self, returned: Returned | None, first: int, last: int) -> str | None:
        """What replaces the value in `code[first]` to `code[last]` that a function of the type `returned` returns."""
        original = self.text(first, last)
        if returned is Returned.TRUTH and original in ("true", "false"):
            return "false" if original == "true" else "true"
        if returned is Returned.TRUTH:
            return f"!({original})"
        # As `!`, without its warning where the value is a condition between two integer constants.
        if returned is Returned.NUMBER:
            return f"({original}) == 0"
        # The value is still computed, so that what it uses stays used: only what is returned changes.
        if returned is Returned.POINTER and original not in NULL_POINTERS:
            return f"((void)({original}), {NULL_POINTER_IN_C if self.c_language else NULL_POINTER})"
        return None

    def on_one_line(self, first: int, last: int) -> bool:
        return self.code[first].line == self.code[last].line

    def deletions(self) -> Iterator[StatementSite]:
        """The statements that are skipped. Each stays in the source, so that nothing that it uses becomes unused."""
        never = "0" if self.c_language else "false"
        for statement in self.layout.statements:
            if self.is_deleted(statement):
                skipped = f"if ({never}) {{ {self.text(statement.start, statement.end)} }}"
                yield self.site(STATEMENT_DELETION, statement.start, statement.end, skipped)

    def is_deleted(self, statement: Statement) -> bool:
        """Whether `statement` calls, assigns or streams, on one line and among the statements of a block."""
        start, end = statement.start, statement.end
        code = self.code
        if not is_operator(code, end, ";") or not self.on_one_line(start, end):
            return False
        if not is_operator(code, start - 1, *BEFORE_A_STATEMENT):
            # The statement of a condition or a loop without braces.
            return False
        if code[start].kind is not TokenKind.IDENTIFIER and not is_operator(code, start, "*", "::", "("):
            return False
        if is_name(code, start, *NOT_DELETED):
            return False
        # A value cast to `void` is said to be unused: skipping that does nothing, unless the value does something.
        cast = self.after_a_cast_to_void(start)
        if not self.does_something(start if cast is None else cast, end):
            return False
        if is_operator(code, end - 1, *STEPS) and not self.assigns(start, end):
            return False
        return not self.declares(start, end) and not self.asserts(start)

    def after_a_cast_to_void(self, start: int) -> int | None:
        """Where what the statement that starts at `code[start]` casts to `void` starts, if it starts with one."""
        texts = [token.text for token in self.code[start : start + 5]]
        if texts[:3] == ["(", "void", ")"]:
            return start + 3
        return start + 5 if texts == ["static_cast", "<", "void", ">", "("] else None

    def does_something(self, start: int, end: int) -> bool:
        """Whether the tokens from `code[start]` to before `code[end]` call, assign, step or stream."""
        code = self.code
        for index in range(start, end):
            if is_operator(code, index, *ASSIGNMENTS, *STEPS, "<<", ">>"):
                return True
            # A call: parentheses after what names or gives a function.
            if index > start and is_operator(code, index, "("):
                if is_identifier(code, index - 1) or is_operator(code, index - 1, ")", "]", ">"):
                    return True
        return False

    def top_level(self, start: int, end: int) -> Iterator[int]:
        """The indices from `start` to before `end` of the tokens outside any brackets of the statement.

        The brackets themselves are among them, those of template arguments too.
        """
        depth = 0
        for index in range(start, end):
            change = self.nesting_change(index)
            depth += min(change, 0)
            if depth == 0:
                yield index
            depth += max(change, 0)

    def nesting_change(self, index: int) -> int:
        token = self.code[index]
        if index in self.template_brackets:
            return 1 if token.text == "<" else -len(token.text)
        return nesting_change(token)

    def assigns(self, start: int, end: int) -> bool:
        return any(self.code[index].text in ASSIGNMENTS for index in self.top_level(start, end))

    def declares(self, start: int, end: int) -> bool:
        """Whether the statement from `code[start]` to `code[end]` declares: a type and then a name, before a value."""
        for index in self.top_level(start, end):
            token = self.code[index]
            if index > start and index in self.layout.declarators:
                # A `*` that a statement starts with dereferences: no type stands before it.
                return True
            template_bracket = index in self.template_brackets
            if token.kind is TokenKind.OPERATOR and not template_bracket and token.text != "::":
                # A value is computed before a type and a name are read.
                return False
            closes_a_type = template_bracket and token.text != "<"
            if is_identifier(self.code, index + 1) and (token.kind is TokenKind.IDENTIFIER or closes_a_type):
                return True
        return False  # pragma: no mutate: a statement that calls or assigns outside template arguments stops the loop

    def asserts(self, start: int) -> bool:
        """Whether the statement that starts at `code[start]` calls a name that matches an assertion pattern."""
        index, parts = start, []
        while is_identifier(self.code, index):
            parts.append(self.code[index].text)
            if not is_operator(self.code, index + 1, "::"):
                break
            index += 2
        if not is_operator(self.code, index + 1, "("):
            return False
        name = "::".join(parts)
        return any(fnmatch.fnmatchcase(name, pattern) for pattern in self.assertions)

    def bodies(self) -> Iterator[StatementSite]:
        """The bodies of the functions that return nothing, which return at once."""
        statements: dict[int, list[Statement]] = {}
        for statement in self.layout.statements:
            statements.setdefault(statement.block, []).append(statement)
        for opening, declaration in self.declarations.items():
            closing = self.layout.blocks[opening].closing
            if closing is None or closing == opening + 1:
                continue
            if is_name(self.code, opening + 1, "return"):
                continue
            if _returned(self.code, declaration, opening) is not Returned.NOTHING:
                continue
            if _never_returns(self.code[declaration.start : opening]):
                # A `return` in it is undefined behavior, and the compiler warns about it.
                continue
            held = statements.get(opening, [])
            if len(held) == 1 and self.is_deleted(held[0]):
                # Skipping its one statement is the same mutant.
                continue
            yield self.site(STATEMENT_DELETION, opening, opening, LEFT_AT_ONCE, self.code[declaration.name].line)


def _never_returns(declaration: Sequence[Token]) -> bool:
    """Whether the tokens of the `declaration` of a function say that it does not return, by name or by a macro."""
    return any(token.kind is TokenKind.IDENTIFIER and "noreturn" in token.text.lower() for token in declaration)


@dataclass(frozen=True, slots=True)
class _Declaration:
    """The declaration of a function whose body is a block of the layout, by the indices of its tokens."""

    start: int
    # Where its name starts, with the classes and the namespaces that qualify it.
    name: int
    # Its own name, or the `operator` that the name of an operator function starts with.
    function: int
    # Where its parameters open.
    parameters: int


def _declaration(code: Sequence[Token], block: Block, openings: Mapping[int, int]) -> _Declaration | None:
    """The declaration of the function whose body is `block`: None for a lambda, a block or what declares nothing.

    `openings` are those of `_template_openings`.
    """
    if block.declaration is None or block.parameters is None or block.parameters == block.declaration:
        return None
    operators = [index for index in range(block.declaration, block.parameters) if is_name(code, index, "operator")]
    function = operators[-1] if operators else _before_template_arguments(openings, block.parameters - 1)
    name = function
    while is_operator(code, name - 1, "::") and is_identifier(
        code, qualifier := _before_template_arguments(openings, name - 2)
    ):
        # The class or namespace of the name, and the arguments of a class template.
        name = qualifier
    return _Declaration(block.declaration, name, function, block.parameters)


def _owners(layout: Layout) -> dict[int, int]:
    """For each block, by where it opens, where the body of the function or the lambda that it is in opens."""
    owners: dict[int, int] = {}
    open_bodies: list[tuple[int, Block]] = []
    for opening, block in sorted(layout.blocks.items()):
        while open_bodies and _closed_before(open_bodies[-1][1], opening):
            open_bodies.pop()
        if block.kind is not BlockKind.BLOCK:
            open_bodies.append((opening, block))
        if open_bodies:
            owners[opening] = open_bodies[-1][0]
    return owners


def _closed_before(block: Block, index: int) -> bool:
    """Whether `block` closes before `tokens[index]`, a token of another block."""
    if block.closing is None:
        # A block that the source does not close holds the rest of it.
        return False
    return index not in range(block.closing)


def _template_openings(code: Sequence[Token], template_brackets: frozenset[int]) -> dict[int, int]:
    """For each `>` or `>>` that closes template arguments, by its index, where the outermost list that it closes opens."""
    openings: dict[int, int] = {}
    open_lists: list[int] = []
    for index in sorted(template_brackets):
        if code[index].text == "<":
            open_lists.append(index)
            continue
        closed = open_lists[-len(code[index].text) :]
        del open_lists[-len(code[index].text) :]
        if closed:
            openings[index] = closed[0]
    return openings


def _before_template_arguments(openings: Mapping[int, int], index: int) -> int:
    """`index`, or where the name stands whose template arguments `tokens[index]` closes, as `f` in `f<int>`."""
    return openings[index] - 1 if index in openings else index


def _returned(code: Sequence[Token], declaration: _Declaration, opening: int) -> Returned | None:
    """What the function of `declaration`, whose body opens at `code[opening]`, returns, when its tokens show it."""
    function, parameters = declaration.function, declaration.parameters
    after_operator = function + 1
    if is_name(code, function, "operator") and is_identifier(code, after_operator):
        if not is_name(code, after_operator, "new", "delete"):
            # A conversion function returns the type that it is named after.
            return _type_of(_type_words(code[function:parameters]))
    words = _type_words(code[declaration.start : declaration.name])
    if not words or words[-1].text != "auto":
        return _type_of(words)
    # `auto` is the type that a `->` after the parameters names: the last word before the body, as for any type.
    return _type_of(_type_words(code[parameters:opening]))


def _type_words(tokens: Sequence[Token]) -> list[Token]:
    """`tokens` without the qualifiers, specifiers and macros that they end with."""
    words = list(tokens)
    while words and (words[-1].text in NOT_A_TYPE or MACRO.fullmatch(words[-1].text) is not None):
        words.pop()
    return words


def _type_of(words: Sequence[Token]) -> Returned | None:
    """What a type is that ends with the last of `words`, or None for any other than those of `Returned`."""
    if not words:
        return None
    last = words[-1]
    if last.kind is TokenKind.OPERATOR:
        return Returned.POINTER if last.text == "*" else None
    if last.text == "void":
        return Returned.NOTHING
    if last.text in TRUTH_WORDS:
        return Returned.TRUTH
    return Returned.NUMBER if last.text in NUMBER_WORDS else None
