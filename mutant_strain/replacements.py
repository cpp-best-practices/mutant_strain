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
# The classes, in the order of the table.
OPERATOR_CLASSES = tuple(dict.fromkeys(operator_class for operator_class, _ in REPLACEMENTS.values()))
