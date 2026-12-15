"""The mutation operators: what each operator of a source is replaced by, and the class its mutants belong to."""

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
    "%=": ("asr", ("*=",)),
    "&": ("bor", ("|",)),
    "|": ("bor", ("&",)),
    "^": ("bor", ("&",)),
    "<<": ("sor", (">>",)),
    ">>": ("sor", ("<<",)),
    "&=": ("bsr", ("|=",)),
    "|=": ("bsr", ("&=",)),
    "^=": ("bsr", ("&=",)),
    "<<=": ("bsr", (">>=",)),
    ">>=": ("bsr", ("<<=",)),
    "++": ("uor", ("--",)),
    "--": ("uor", ("++",)),
}
# The operators with one operand, which stands before them or after them. Every other one has two.
STEPS = frozenset({"++", "--"})
# What replaces an operator that negates the one operand after it, and gives that operand as it is: `!!ok` is `ok`,
# and `+size` is `size`. The type of the value stays the one that it was. A `-` between two operands is of `aor`.
NEGATIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "!": ("uod", ("!!",)),
    "-": ("uod", ("+",)),
}
# The classes, in the order of the tables.
OPERATOR_CLASSES = tuple(
    dict.fromkeys(operator_class for operator_class, _ in (*REPLACEMENTS.values(), *NEGATIONS.values()))
)
