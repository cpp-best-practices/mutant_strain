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
# The classes of the mutants of statements, which `statements` finds: a returned value replaced, and a statement
# skipped or the body of a function left at once.
STATEMENT_CLASSES = ("rvr", "sdl")
# The classes, in the order of the tables, and those of statements after them.
OPERATOR_CLASSES = (
    *dict.fromkeys(operator_class for operator_class, _ in (*REPLACEMENTS.values(), *NEGATIONS.values())),
    *STATEMENT_CLASSES,
)
# The classes by what studies of mutation testing found, from those whose surviving mutants most often show a gap in
# the tests. No study tells apart the classes of one rank. The README cites the studies.
EFFECTIVENESS: tuple[tuple[str, ...], ...] = (
    # Coupled to real faults more often than other mutants (Just et al.), and the most productive at Google (Petrović
    # et al.): relational operators, logical connectors, and statements deleted.
    ("ror", "lcr", "sdl"),
    # A result that no test checks. PIT replaces returned values by default; no study measured these mutants.
    ("rvr",),
    # Less productive at Google than the relational operators and the connectors.
    ("aor", "asr"),
    # Ranked by no study.
    ("uod", "uor", "bor", "sor", "bsr"),
)
# Where each class stands in `EFFECTIVENESS`: 0 for the most effective.
RANKS = {operator_class: rank for rank, classes in enumerate(EFFECTIVENESS) for operator_class in classes}
