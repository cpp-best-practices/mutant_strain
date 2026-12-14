"""atheris fuzz target: an engine reads any source, and every mutant it finds applies where it says it does.

So does every call an `arid` pattern suppresses. The engines are the lexer and, where its packages are installed as
they are in CI, tree-sitter; cppcheck is a program of its own that reads a file, and is not fuzzed here.

Run it as `python fuzz/fuzz_mutators.py -max_total_time=60`; any libFuzzer option works.

Name `fuzz/corpus` before the options to start from the seeds, as CI does. libFuzzer writes the inputs it finds into
the first folder it is given: name one of your own before `fuzz/corpus` to keep them apart from the seeds.

atheris takes the first byte of an input for the encoding of the rest, so a seed is not a source file as it is: it
starts with `A`, which has the rest read as ASCII, or with the byte 2, which has it read as UTF-16.
"""

import sys

import atheris

with atheris.instrument_imports():
    from mutant_strain.lexer import tokenize
    from mutant_strain.mutators import Engine, apply_mutant, engine_is_available, generate_mutants, suppressions

ENGINES = [engine for engine in (Engine.LEXER, Engine.TREE_SITTER) if engine_is_available(engine)]


def check_tokens_lie_in_the_source(source: str) -> None:
    for token in tokenize(source):
        if source[token.offset : token.offset + len(token.text)] != token.text:
            raise AssertionError(f"token {token!r} is not at its offset")


def check_mutants_replace_only_their_operator(source: str, engine: Engine) -> None:
    for mutant in generate_mutants("fuzz.cpp", source, engine=engine):
        mutated = apply_mutant(source, mutant)
        end = mutant.offset + len(mutant.replacement)
        original_end = mutant.offset + len(mutant.original)
        if mutated[: mutant.offset] != source[: mutant.offset] or mutated[end:] != source[original_end:]:
            raise AssertionError(f"mutant {mutant!r} changed more than its operator")
        if mutated[mutant.offset : end] != mutant.replacement:
            raise AssertionError(f"mutant {mutant!r} did not write its replacement")


def check_arid_calls_lie_in_the_source(source: str) -> None:
    for start, end in suppressions(source, ["std::*", "LOG*"]).calls:
        if not 0 <= start < end <= len(source):
            raise AssertionError(f"the arid call from {start} to {end} is not in a source of {len(source)}")


def test_one_input(data: bytes) -> None:
    source = atheris.FuzzedDataProvider(data).ConsumeUnicodeNoSurrogates(len(data))
    check_tokens_lie_in_the_source(source)
    for engine in ENGINES:
        check_mutants_replace_only_their_operator(source, engine)
    check_arid_calls_lie_in_the_source(source)


def main() -> None:
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
