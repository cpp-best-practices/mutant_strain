<img width="320" height="294" alt="mutant_strain-scaled" src="https://github.com/user-attachments/assets/a8a2b402-5f9c-4953-85fb-ae967ec555a2" />


# mutant_strain

[![ci](https://github.com/cpp-best-practices/mutant_strain/actions/workflows/ci.yml/badge.svg)](https://github.com/cpp-best-practices/mutant_strain/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/cpp-best-practices/mutant_strain/badge)](https://scorecard.dev/viewer/?uri=github.com/cpp-best-practices/mutant_strain)

**Mutation testing for C++ projects built with CMake and tested with CTest.**

mutant_strain changes your code in small ways (`<` becomes `<=`, `&&` becomes `||`) and checks whether your tests notice. Every mutant that survives points at a test that runs the code but doesn't really check it.

![The mutant_strain run --ui live TUI in a 120x36 terminal: the Survivors tab lists three survivors and shows the selected one with its coverage, a hint and a highlighted diff](docs/images/tui-120x36.png)

*`mutant_strain run --ui live` on `tests/fixtures/sample_project` after the run, with the second survivor selected.*

> **Status:** alpha, version 0.1.0, installed from this repository. It runs real projects from start to finish. The
> options, `mutant_strain.toml` and the reports can still change, and [Limitations](#limitations) lists what it does not
> do.

---

## Why mutant_strain

- **One build per mutant:** the tests that cover a mutant run fastest first until one detects it. `--strategy per-test` works through one test at a time, so the first results come without a baseline of the whole suite, for a build per test.
- **Works with your toolchain:** GCC or Clang, Ninja or Makefiles, C++ or C. No compiler plugin required.
- **Sanitizers count:** a mutant caught by ASan or UBSan counts as killed, and is reported separately.
- **Action items, not just a score:** pseudo-tested functions, tests that kill nothing, and a concrete hint for each survivor.
- **Minimal dependencies:** the core is the Python standard library only.

## Requirements

- Python 3.11+
- CMake 3.15+ and CTest
- git, with a clean working tree
- GCC with the `gcov` of the same major version, or Clang with a `gcov` that runs `llvm-cov gcov` (see [Clang](#clang))
- Linux, where it is developed and has run real projects. CI also runs the test suite on macOS. Windows is untested.
- Optional:
  - `tree-sitter`: the engine `--engine auto` picks when it is installed (pip, the `tree-sitter` extra)
  - `cppcheck` 2.13 or later: for `--engine cppcheck` (see [cppcheck versions](#cppcheck-versions))
  - `textual`: the live TUI, `--ui live` (pip, the `ui` extra)

## Install

mutant_strain is not on PyPI yet. Install it from this repository; the distribution, the command and the Python
package are all called `mutant_strain`:

```sh
pip install "git+https://github.com/cpp-best-practices/mutant_strain"   # core
# with the live TUI, and with the tree-sitter engine as well
pip install "mutant_strain[ui] @ git+https://github.com/cpp-best-practices/mutant_strain"
pip install "mutant_strain[tree-sitter,ui] @ git+https://github.com/cpp-best-practices/mutant_strain"
```

The `tree-sitter` extra is worth having: it is the engine `--engine auto` prefers, because it parses the source, where
the built-in lexer goes by where the tokens stand ([What is mutated](#what-is-mutated)).

`mutant_strain --version` prints the version and, for a copy from git, its commit, as in `mutant_strain 0.1.0 (e18941d)`.
Every run starts its output with the same line, so a log or a bug report names what wrote it.

## Quick start

### 1. Configure a build for mutant_strain

mutant_strain needs coverage, sanitizers and a compilation database:

```sh
cmake -S . -B build-mutation -G Ninja \
  -DCMAKE_BUILD_TYPE=Debug \
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
  -DCMAKE_CXX_FLAGS="--coverage -fsanitize=address,undefined -fno-omit-frame-pointer -D_GLIBCXX_ASSERTIONS -ftrivial-auto-var-init=pattern" \
  -DCMAKE_EXE_LINKER_FLAGS="--coverage -fsanitize=address,undefined"
cmake --build build-mutation
```

A C project takes the same flags in `CMAKE_C_FLAGS`, without `-D_GLIBCXX_ASSERTIONS`, which only the C++ standard
library reads. A project with both languages sets both variables. A project that builds shared libraries also needs the
linker flags in `CMAKE_SHARED_LINKER_FLAGS`.

Use a build folder of its own, as above: mutant_strain rebuilds it for every mutant. Before it mutates anything it
checks the folder against these flags, and says which one is missing and why it matters ([safety nets](#safety-nets)).

#### Clang

Clang takes the same flags. mutant_strain reads coverage with `gcov`, and `gcov` only reads the data of its own
compiler, so put a `gcov` first on `PATH` that runs the `llvm-cov gcov` of the Clang that builds the project:

```sh
mkdir -p ~/llvm-gcov && printf '#!/bin/sh\nexec llvm-cov-21 gcov "$@"\n' > ~/llvm-gcov/gcov && chmod +x ~/llvm-gcov/gcov
PATH=~/llvm-gcov:$PATH mutant_strain run --build-dir build-mutation
```

Clang's source-based coverage (`-fprofile-instr-generate`) is not read: build with `--coverage`.

The tests and the builds of a run do not see `DEBUGINFOD_URLS`, which Ubuntu sets in every shell. With it, the
symbolizer of Clang's sanitizers asks a debug server before it finishes a report: 16 s for a report that takes 0.1 s.
That is longer than the timeout of a small test, so a mutant that a sanitizer had caught was reported as `timeout`.

### 2. Run it

```sh
mutant_strain run --build-dir build-mutation              # all tests
mutant_strain run --build-dir build-mutation -R parser    # only tests matching "parser"
mutant_strain run --build-dir build-mutation --since main # only lines changed since main
```

Add `--ui live` (with the `ui` extra installed) to watch the run in a full-screen TUI, described [below](#live-tui).

### 3. Read the results

This is a run on the small project in `tests/fixtures/sample_project`, from its first baseline on, with the paths
shortened. Every mutant gets a line as soon as its result is known:

```text
▸ Baseline 1/2: sample_tests
  ✓ baseline passed in 0.03s; mutants time out after 10s
  ✓ the tests write coverage data for project sources

▸ Baseline 2/2: other_tests
  ✓ baseline passed in 0.03s; mutants time out after 10s

▸ Mutants
  · src/sample.cpp: 7 mutants on 6 lines
  [1/7] survived               src/sample.cpp:7:13 [ror] `<` → `<=`  sample_tests: 0.03s, not_reached  id 37a280a5  ETA 7s
  [2/7] survived               src/sample.cpp:7:13 [ror] `<` → `>=`  sample_tests: 0.03s, not_reached  id 31b12689  ETA 6s
  [3/7] survived               src/sample.cpp:11:44 [lcr] `&&` → `||`  sample_tests: 0.03s, not_reached  id f1fd22af  ETA 5s
  [4/7] killed_by_sanitizer    src/sample.cpp:13:49 [aor] `*` → `/`  sample_tests: 0.14s  id ad01f1ba  ETA 4s
  [5/7] ignored                src/sample.cpp:15:38 [aor] `+` → `-`  sample_tests: line suppressed by a mutate-off comment  id 15789913  ETA 2s
  [6/7] compile_error          src/sample.cpp:19:15 [aor] `-` → `+`  sample_tests: rejected by -fsyntax-only  id fbe36316  ETA 1s
  [7/7] survived               src/sample.cpp:3:40 [aor] `+` → `-`  other_tests: 0.03s  id 75d7c8b2  ETA 0s
  [7/7] killed                 src/sample.cpp:3:40 [aor] `+` → `-`  sample_tests: 0.03s  id 75d7c8b2  ETA 0s
  ✓ sources restored and rebuilt (0.4s)
  sample_tests   score 40.0%   killed 1  sanitizer 1  timeout 0  survived 3
  other_tests    score 0.0%   killed 0  sanitizer 0  timeout 0  survived 1

▸ Survivors (3)
sample_project/src/sample.cpp:7:13: warning: survived [ror] `<` → `<=` (not_reached)
    7 |   if (value < 0) { return 0; }
      |             ^
      |             <=
sample_project/src/sample.cpp:7:13: warning: survived [ror] `<` → `>=` (not_reached)
    7 |   if (value < 0) { return 0; }
      |             ^
      |             >=
sample_project/src/sample.cpp:11:44: warning: survived [lcr] `&&` → `||` (not_reached)
   11 | bool both(bool lhs, bool rhs) { return lhs && rhs; }
      |                                            ^~
      |                                            ||

▸ Patterns
  · hotspot: clamp_to_zero() in sample.cpp has 2 survivors: 2 not_reached

▸ Action items
  1. clamp_to_zero() is pseudo-tested: 2 mutants survive in it and none is detected, so nothing checks its result
  2. test other_tests kills nothing: its assertions never fail on a mutant
  3. src/sample.cpp:7 `<` → `<=` survived (not_reached): add a test input that takes the other branch
  4. src/sample.cpp:7 `<` → `>=` survived (not_reached): add a test input that takes the other branch
  5. src/sample.cpp:11 `&&` → `||` survived (not_reached), the only mutant tested in both(): add a test input that takes the other branch

▸ Files
  src/sample.cpp   40.0%   7 mutants  2 detected  3 survived

▸ Summary
  mutants   7   killed 1  killed_by_sanitizer 1  survived 3  compile_error 1  ignored 1
  mutation score 40.0%
  html      mutant_strain-report/index.html
  markdown  mutant_strain-report/summary.md
  report    mutant_strain-report/report.json
  events    mutant_strain-report/events.jsonl

finished after 5.7s
```

A mutant has a line for each test that ran on it: the tests that execute its line run fastest first, until one
detects it. It counts once in the summary, however many tests were given it: the `+` → `-` on line 3 survives
`other_tests`, and is killed all the same, because `sample_tests` kills it. The score of a test is the score of the
mutants on the lines that test executes.

**Action items** come first when you read a run: a function that is *pseudo-tested* is executed by the tests, and none
of its mutants is detected, so nothing checks what it returns. It takes two surviving mutants or more to say so. A
single survivor shows one case that no test has, and its own line says that it is all that was tested of its function.

With many survivors, start with the **patterns**. They group survivors that make the same kind of change in the same
file, such as every `&&` → `||` or every comparison moved by one at its limit, and each group names the test that would
kill all of them. Each survivor is in one group at most. **Hotspots** are the functions with the most survivors.
These are the patterns of a run on zlib's `uncompr.c`:

```text
▸ Patterns
  · 7 survivors change an arithmetic operator in uncompr.c: assert the computed values, not just that there are results
  · 4 survivors move a comparison's limit by one in uncompr.c: add a test exactly at the limit
  · 4 survivors invert a comparison in uncompr.c: add a test on each side of the comparison
  · 3 survivors turn `||` into `&&` in uncompr.c: add an input that satisfies only one of the alternatives
  · 2 survivors swap `==` and `!=` in uncompr.c: add a test where the values are equal and one where they differ
  · hotspot: uncompress2_z() in uncompr.c has 21 survivors: 14 not_reached
```

A mutant in the call of an **assertion macro** changes what is asserted: `assert(index < size)` becomes
`assert(index <= size)`. A test that passes detects that only when the changed assertion fails, and few tests break a
precondition on purpose, so many of these mutants survive: 27 of the 86 survivors of a run on tinyxml2, and 89 of
the 295 of one on double-conversion. They are tested like every other mutant and reported apart. The survivors in the
calls of one macro are one pattern and one action item, the line of each survivor names the macro, and the summary
gives the score without the mutants in assertions under the score that counts them:

```text
▸ Patterns
  · 27 survivors in calls of `TIXMLASSERT`: a changed assertion that still holds; test that the assertion fails, or name `TIXMLASSERT` under `arid` in mutant_strain.toml to leave its calls unmutated

▸ Summary
  mutation score 77.3%
  79.5% without the 91 mutants in assertion macros, 27 of which survived
```

`--threshold` checks the first of the two scores. [`assertions`](#configuration) says which names are assertion
macros.

## Live TUI

`mutant_strain run --ui live` shows the run in a full-screen TUI built on [Textual](https://textual.textualize.io/). Without
Textual installed, it warns and prints plain output instead. Use the keyboard or the mouse.

| View | Shows |
|------|-------|
| `1` Run | The mutated code as a highlighted diff, the mutant queue with each result and time, findings and the build log |
| `2` Survivors | Each survivor with its coverage, the tests it survived, a hint and its source, and the score of each file |
| `3` Mutants | Every mutant so far, filtered by state, with the same details |
| `4` Stats | The [safety nets](#safety-nets) the configuration let fail, why each matters and how to fix it; scores by file, operator and test; the slowest mutants |
| `5` Log | The full console output |

Above the views, the header shows the score with its history, the totals, the elapsed time and an estimate of the time
left. When a safety net fails but its level is `warn` or `ignore`, a `! N safety nets off` badge appears there; click it
for the details. It is red when one of those nets errors by default, because then a mutant that breaks the code can
survive, and each survivor's details carry the same caution. Under it, a bar has one cell per mutant, colored by its result: hover to name a mutant, click to show it in the
queue.

| Key | Does |
|-----|------|
| `1`–`5`, `tab`, `shift+tab` | Switch views; or click a tab |
| `↑` `↓`, `PgUp` `PgDn` | Move through a list; in Run, look at another mutant while the run goes on |
| `enter` | In Run, open the selected mutant in Mutants |
| `f` | In Run, follow the running mutant again; in Mutants, show the next state filter |
| `p` | Pause before the next mutant starts, with the sources unmutated; press again to resume |
| `ctrl+c` | Stop the run: mutant_strain restores the sources and writes the reports, as with `--resume` |
| `q` | Leave once the run has finished, then print the plain summary |
| `?`, `ctrl+p` | Show every key; open the command palette, which also changes the theme |

## How it works

1. **Baseline:** run each selected test unmutated and collect its coverage. A test that fails, reports UB or times
   out is excluded.
2. **Generate mutants** on the lines the tests executed, in a fixed, reproducible order.
3. For each mutant:
   1. Mutate the source, with the original saved to a journal first.
   2. Reject it early if `-fsyntax-only` fails, or without touching the source if it is [known to break the build](#build-cache).
   3. Rebuild incrementally with `cmake --build`. If the build itself runs the project's code, such as unit tests in a post-build step, a mutant that fails there is `killed` by the build; mutant_strain warns once, because such a step has no timeout and tests every mutant twice.
   4. Run the tests that execute the mutated line, fastest first, until one detects the mutant, and classify the
      result.
   5. Restore the file, always, even on Ctrl-C.

That is `--strategy per-mutant`, the default: a mutant is built once, however many tests cover it. `-j N` runs up to N
of a mutant's tests at once. A test is not given the mutants that a faster test already killed, and a test that was
not given every mutant has no score of its own: its line reads `n/a (3 skipped: killed by an earlier test)`.

`--strategy per-test` turns the two loops around: it takes one test at a time, runs its baseline, and builds and runs
every mutant on its lines for that test alone. Each test then has a result for each mutant it covers, so the reports
show every test that detects a mutant, and the first results come without a baseline of the whole suite. The price is
a build for each test that covers a mutant. With `per-test`, `--skip-killed` leaves out of a test the mutants that an
earlier test already killed. The score of the run is the same under either strategy.

Interrupted runs continue with `--resume`.

### What is mutated

Only the lines a selected test executes, in the files of the project: under the source folder, outside the build folder,
not matched by `exclude`, and not [test code](#configuration).

| Class | Operators | Each is replaced by |
| --- | --- | --- |
| `ror` | `<` `<=` `>` `>=` | the comparison moved by one at its limit, and its opposite: `<` gives `<=` and `>=` |
| `ror` | `==` `!=` | the other |
| `lcr` | `&&` `\|\|` | the other |
| `aor` | `+` `-` `*` `/` `%` | `+` ↔ `-`, `*` ↔ `/`, `%` → `*` |
| `asr` | `+=` `-=` `*=` `/=` `%=` | `+=` ↔ `-=`, `*=` ↔ `/=`, `%=` → `*=` |
| `bor` | `&` `\|` `^` | `&` ↔ `\|`, `^` → `&` |
| `sor` | `<<` `>>` | the other |
| `bsr` | `&=` `\|=` `^=` `<<=` `>>=` | `&=` ↔ `\|=`, `^=` → `&=`, `<<=` ↔ `>>=` |
| `uor` | `++` `--` | the other |
| `uod` | `!` `-` before their one operand | what gives the operand as it is: `!ok` gives `!!ok`, and `-size` gives `+size` |

A `<<` or `>>` that writes to a stream or reads from one is no shift, and is left alone. No engine knows the types of
the operands, so it is told by how the chain of operators is used: a string is one of its operands or a character
follows a `<<`, as in `out << "total " << count << '.'`, or the chain is a statement of its own, as in `out << count;`,
where a shift would do nothing. Stream output that is neither, as in `return out << count;`, stays a mutant that does
not compile.

An arithmetic operator beside a string literal is left alone as well: `"total " + name` joins two strings, and a
string has no `-`, so the mutant would never compile. Between two names, as in `prefix + name`, only the types tell,
and such a mutant stays one that does not compile.

A `++` or `--` is swapped wherever it changes a value, before its operand or after it, and in the step of a loop
as well: a loop that steps the wrong way is detected like any other change, and where it is not, no test runs that
loop a second time. The `++` of `operator++` is a name, and is left alone.

A `!` or a `-` before its one operand is cancelled where it stands: `!!ok` is `ok`, and `+size` is `size`. Nothing is
deleted, so the value keeps the type that it had: `return !handle;` gives a `bool` where `handle` is a smart pointer,
and `return handle;` would not compile. The `-` of a number, as in `-1`, belongs to that constant and is left alone,
and so are the `!` and `-` of `operator!` and `operator-`. `!(a < b)` without its `!` is what `ror` makes of the `<`
as well, so that mutant is made twice.

The statements in the body of a function have mutants of their own, which say most directly that nothing checks what
a function does:

| Class | Statements | Each is replaced by |
| --- | --- | --- |
| `rvr` | a `return` with a value, in a function that returns `bool`, a number or a pointer | a value that differs: `true` ↔ `false`, another `bool` `ok` gives `!(ok)`, a number `n` gives `(n) == 0`, which is `1` where `n` is `0` and `0` elsewhere, and a pointer `p` gives `((void)(p), nullptr)` |
| `sdl` | a statement that calls, assigns or streams | the same statement, skipped: `count(item);` gives `if (false) { count(item); }` |
| `sdl` | the body of a function that returns nothing, when it holds more than the one statement that is skipped | the body, left at once: `{` gives `{ return;` |

The type of a returned value is read from the declaration of its function: the type before its name, or the one after
the `->` of an `auto` function. A value of any other type, such as a class, an enumeration or a reference, and what a
lambda returns have no mutant: without the types, no replacement is known to compile and to differ from the value.
`{}` would compile, but where a function returns `XML_SUCCESS` or `Z_OK`, it is that value. A null pointer that is
returned has no mutant either. In a function that returns `bool`, `return a < b;` gives `!(a < b)`, which is what
`ror` makes of the `<` as well where neither value is NaN, and `return !ok;` gives `!(!ok)`, which `uod` makes too:
those mutants are made twice.

What a mutant takes out stays in the source, so that nothing that it uses becomes unused: a skipped statement is still
compiled, a body that is left at once keeps its statements after the `return`, and a returned pointer is still
computed before the null pointer is returned. Deleted instead, 8% of the assignments and 14% of the calls on executed
lines of five projects leave a parameter or a variable unused, and so does an emptied body in 75% of the functions,
and a null pointer returned in place of the value in 18% of the functions: `-Wall -Wextra` warns about each, and
`-Werror` would reject the mutant. Of the 5,061 mutants of `rvr` and `sdl` on the executed lines of tinyxml2, zlib,
double-conversion, jsoncpp and fmt, 9 do not compile (0.2%), all in the code that fmt evaluates at compile time, and
3 add a warning: a null pointer passed on where fmt says it must not be, a shift by a negative count in a constant,
and a body that returns although its function is declared `noreturn` in a header.

A skipped statement calls, assigns or streams with `<<` or `>>`: skipping `x.size;` or `(void)unused;` would change
nothing. Nor are these skipped: a declaration, what a keyword starts (`return`, `break`, `delete`, `throw`, `goto`), a
`++` or `--` that is the whole statement, which `uor` has, the statement of a condition or a loop without braces, and
the calls of the [`assertions`](#configuration) macros, which only a test that makes the assertion fail would detect.
Neither class goes on over more than one line: a returned value or a statement that does has no mutant. A body counts
as executed where its function's name is, which is where a compiler counts the call of the function, and the body of a
function declared not to return, as `[[noreturn]]` or by a macro with `NORETURN` in its name, is never left. In a `.c`
file the null pointer is `(void *)0`, and a statement is skipped with `if (0)`. The statements of a lambda without
parameters in parentheses, as in `[&] { flush(); }`, are not read as statements, and have no mutant; the bodies of
constructors and destructors, which have no type to say that they return nothing, are not left at once.

[`operators`](#configuration) chooses the classes, and [Why each class](#why-each-class) says what a survivor of each
class tells about the tests.

Three engines find the operators, and the choice does not change the outcome of a mutant, only which mutants there
are:

| Engine | Needs | Of the mutants that compile, it finds | Of its mutants, do not compile |
| --- | --- | --- | --- |
| `tree-sitter` | the `tree-sitter` extra | 99.9% | 3.0% |
| `lexer` | nothing | 100% | 3.0% |
| `cppcheck` | [`cppcheck` 2.13 or later](#cppcheck-versions) on `PATH` | 99.9% | 0.3% |

The figures are from [a comparison on five projects](https://github.com/cpp-best-practices/mutant_strain/issues/99);
the lexer's second one is from the same mutants since it tells a declaration from an expression (it was 12.9%),
those of `tree-sitter` since it asks the lexer where its tree shows a guess (they were 99.6% and 3.8%), and those of
`cppcheck` since it reads the types in its dump and asks the lexer where it has none (they were 81.6% and 5.7%) and
since it reads each file as the build does (they were 85.8% and 2.6%).
Leaving the arithmetic on string literals alone took 37 mutants that do not compile from each engine. The figures
are for `ror`, `lcr`, `aor` and `asr`. Of the 1,164 mutants of `bor`, `sor` and `bsr` on executed lines of the same
projects, 17 do not compile (1.5%), with either of the first two engines: a class that has `<<=` and no `>>=`, a
shift that overflows in a constant expression, and stream output that is told by neither sign above.
Of the 793 mutants of `uor`, 45 do not compile (5.7%), all of them in fmt: 42 step an output iterator back, which
has no `--`, and 3 break the parsing of a format string that fmt does at compile time.
All 807 mutants of `uod` compile.
`--engine auto` takes `tree-sitter` when it is installed and the `lexer` otherwise. `cppcheck` is for those who ask for
it. It reads every header that a file includes, which took 0.8 s a file on ten projects, four times what a file read
alone takes, once for each file of a run. And it stops the run at a file that it cannot parse: 35 of the 281 files of
those projects, 32 of them headers that no source of the build includes, which were a third of the files before it
read them as the build does. `tree-sitter` and the lexer resolve no types, and the types do not rule out every
replacement that does not compile, so some mutants are not valid code: those are `compile_error`, and outside the
score.

The lexer has no parse tree, so it reads `Node* next` and `Node& next` as declarations by where they stand: at
namespace or class scope, in the parameters of a function, of a lambda or of a `catch` clause, after `const` or
`volatile`, at the start of a statement or of a condition. Where that does not settle it, as in the arguments of a
macro that a function calls, the `*` or `&` stays an operator and the compiler rejects its mutant.

`tree-sitter` parses the source, but C++ cannot be parsed without knowing which names are types, so its parser
guesses as well. Where the tree shows a guess, the lexer is asked: for a token that the parser could not place, for
`a < b && c > -d`, which reads as a template `a` with the argument `b && c`, for a constructor after a macro,
which reads as a bit-field, and for an expression with a part that the parser could not place, as the parameters of a
constructor are when its class is named after a macro.

`cppcheck` is the one engine with types: those of the standard library, of the file it reads and of the headers of
the project that the file includes. It reads a file as the build does: with the folders of headers and the macros of
the command that compiles it, or, for a header, of the first source that includes it. The macros are those that the
compiler defines with the options of that command, `-D` and `-U` among them, so `cppcheck` reads the one configuration
that the build compiles, and a test of what the compiler supports, such as `__has_cpp_attribute`, says no. A header
that no source of the build includes is read alone, without the headers of the project, and so is a file that
`cppcheck` cannot parse as the build reads it, which the run notes. `cppcheck` leaves alone the difference of two
pointers or of two iterators, whose sum does not compile, and arithmetic on a string or another container. A pointer
or a reference to a type that it does not know is an operator for it, so the lexer is asked about every `*`, `&` and
`&&` it finds. The lexer also stands in where `cppcheck` says nothing. `cppcheck` gives what a macro of the source
expands to the place of the call, so an operator that it reads in the arguments of `CHECK(a < b)` is mutated where
the lexer finds it between the parentheses. And the dump lacks the branches of the preprocessor that the build does
not compile, such as `#if FAST_PATH > 1` where `FAST_PATH` is 1, and, for a file read alone, those that depend on a
definition: the code between two of `#if`, `#else` and `#endif` that it has no token of has the operators of the
lexer.

`constexpr` and `consteval` functions that only the compiler evaluates run no line, so no test "executes" them.
mutant_strain finds them in the files the test programs are compiled from, lists their lines as not mutated, and mutates
them with `--compile-time`: a mutant that makes a `static_assert` fail is `killed_at_compile_time`.

### cppcheck versions

`--engine cppcheck` needs cppcheck 2.13 or later. It refuses an older one, or one whose version it cannot read, with
what `cppcheck --version` says. Each version below was built from its release and run on the five projects of the
table of engines above ([#143](https://github.com/cpp-best-practices/mutant_strain/issues/143)). CI builds the first
and the last of them and runs the tests with each.

| cppcheck | Shipped by | Of the mutants that compile, it finds | Of its mutants, do not compile |
| --- | --- | ---: | ---: |
| 2.13.0 | Ubuntu 24.04 | 99.9% | 0.4% |
| 2.14.2 | Alpine 3.21 and 3.22 | 99.9% | 0.4% |
| 2.17.1 | Debian 13 | 99.9% | 0.4% |
| 2.18.3 | Fedora 41 to 43, Alpine 3.23 | 99.9% | 0.3% |
| 2.19.0 | Ubuntu 26.04 | 99.9% | 0.3% |
| 2.20.1 | Fedora 44 | 99.9% | 0.3% |
| 2.21.1 | FreeBSD, MacPorts | 99.9% | 0.3% |
| 2.22.0 | Debian 14, Fedora 45 | 99.9% | 0.3% |
| 2.23.0 | Homebrew, Arch Linux | 99.9% | 0.3% |

Older versions lose mutants without a word. 2.7 to 2.10 (Ubuntu 22.04, EPEL 9, Debian 12) do not report a macro that
they cannot expand: they dump what they made of the file, and the engine would mutate that rather than stop. 2.11 and
2.12 cannot read a source of zlib. A version newer than the last one tested is taken.

### Why each class

A surviving mutant says that no test detects a change to the code, and what the change was says what the tests miss.
Some classes make changes that point at a gap in the tests more often than others. `--order effectiveness`, the
default, tries the classes in the order below, the cheapest mutants first within a rank, and `--max-per-line` keeps
the mutants of a line whose classes come first. The rank follows what studies of mutation testing found, and the
classes of one rank are as effective as far as the studies tell:

1. **`ror`, `lcr` and `sdl`.** [Just et al.](https://doi.org/10.1145/2635868.2635929) compared mutants with 357 real
   faults of five Java projects. Relational operator replacement, conditional operator replacement and statement
   deletion "mutants are more often coupled to real faults than other mutants", and none of the three "is known to
   generate a disproportionate number of equivalent mutants". At Google, which shows surviving mutants in code
   review, the feedback of developers rated 84.1% of the relational operator mutants productive, and "ROR, LCR, and
   SBR mutants show similar productivity" ([Petrović et al.](https://arxiv.org/abs/2102.11378)): those of
   relational operators, logical connectors and removed statement blocks.
   - A survivor of `ror` says that no test tells the limit of a comparison from the values beside it. In tinyxml2,
     `input < 0x80` and `input < 0x800` in the UTF-8 encoder survive as `<=`: no test encodes a code point at a
     limit. It is an equivalent mutant where the limit cannot change the result, as `while (i < j)` in a reversal of
     digits, where `i == j` swaps a digit with itself.
   - A survivor of `lcr` says that no test makes the two conditions differ. tinyxml2's
     `FirstChild() && FirstChild()->ToText()` survives as `||`: no test asks an element without children for its
     text, which with `||` would dereference a null pointer.
   - A skipped statement that survives says that no test checks what it does. tinyxml2's tests never print a CDATA
     section, so `Write( "<![CDATA[" );` can be skipped. A body that is left at once and survives belongs to a
     pseudo-tested function: the tests run it, yet none fails without it. [Niedermayr et
     al.](https://arxiv.org/abs/1611.07163) named such functions, and [Vera-Pérez et
     al.](https://arxiv.org/abs/1807.05030) found that "pseudo-tested methods exist in all our subjects". A skipped
     statement is an equivalent mutant where what it sets is set again before it is read, or never read, as
     `va_end(va);` or a counter of the memory pools of tinyxml2.
2. **`rvr`.** A survivor says that no test checks what a function returns. zlib's `test/example.c` calls
   `gzputc(file, 'h');` and `deflateParams(...)` and never looks at the result, and tinyxml2's tests never check what
   `XMLUtil::ToInt` returns when it succeeds. [PIT](https://pitest.org/quickstart/mutators/), the mutation tester for
   Java, replaces returned values without being asked (`TRUE_RETURNS`, `FALSE_RETURNS`, `PRIMITIVE_RETURNS`,
   `NULL_RETURNS` and `EMPTY_RETURNS`), but the studies above did not measure these mutants, so `rvr` ranks below the
   classes that they did. It is an equivalent mutant where the callers cannot tell the values apart: zlib's helpers
   in `gzread.c` and `gzwrite.c` return 0 for success and -1 for an error, and their callers compare only with -1,
   so `(0) == 0`, which is 1, is a success as well; and where a check of the CPU only chooses between a fast way and
   a slow way to the same result.
3. **`aor` and `asr`.** At Google "AOR and UOI mutants show noticeably lower productivity" than the other three. A
   survivor says that no test checks a computed value exactly. In tinyxml2, `p += 2` survives as `p -= 2` in the
   normalisation of newlines: no test compares the text of a CR LF input. It is an equivalent mutant where an
   operand makes no difference, as `value * 1` and `value / 1`.
4. **`uod`, `uor`, `bor`, `sor` and `bsr`.** No study above measured them. Google's UOI inserts a unary operator
   (`a` becomes `a++` or `a--`, and `b` becomes `!b`), where `uod` takes the effect of a `!` or a `-` away.
   - A survivor of `uod` most often says that no test takes the other branch: 19 of the 23 in tinyxml2,
     double-conversion and zlib were on a branch that no test takes, as `!state->again` at the end of the error
     checks of zlib's `gzread.c`, which decides only after an error. Of those reached, tinyxml2's
     `if ( !hadError )` is one.
   - A survivor of `uor` says that no test checks the value that a step gives. zlib's copy loops in `inffast.c`
     (`*out++ = *from++;`) run in its coverage test, which checks what `inflate` returns and not what it writes;
     tinyxml2 counts its allocations (`++_nAllocs`) for no test to read. It is an equivalent mutant where another
     value is as valid: a step the other way in `longest_match` of zlib's `deflate.c` finds another match, and the
     stream that it gives is as valid, which only its size would tell.
   - A survivor of `bor`, `sor` or `bsr` says that no test checks the bits that a mask keeps, a shift moves or a
     flag sets. zlib's coverage test collects the header of a gzip stream with `inflateGetHeader` and checks what
     `inflate` returns, not the header: `(hold >> 8) & 1`, its text flag, survives as `|` and as `<<`. zlib's
     `example.c` prints the flags that `zlibCompileFlags` shifts into place and compares none of them. It is an
     equivalent mutant where other bits give output that is as valid: `str & s->w_mask` as `|` picks another slot
     of a hash chain, and `chain_length >>= 2` as `<<=` searches longer, so `deflate` finds other matches, which
     only the size of the stream would tell.

### Build cache

A mutant that doesn't compile is a `compile_error` for every test, so mutant_strain builds it only once. The same goes
for one that a `static_assert` kills or a warning rejects:

- Later tests in the same run, and later runs, report it straight away, with no mutation and no rebuild.
- The cache lives in `<build-dir>/mutant_strain-cache/`, one file per commit and compilation database. A new commit or a reconfigured build starts with an empty cache.
- `--no-build-cache` ignores the saved cache and doesn't save to it. Within a run, failures are still remembered.

## Result states

| State | Meaning | Counts toward score |
| --- | --- | --- |
| `killed` | A test failed | Yes |
| `killed_by_sanitizer` | ASan or UBSan caught it, the assertions didn't | Yes, flagged |
| `killed_at_compile_time` | A `static_assert` or another constant evaluation failed when the mutant was built | Yes |
| `timeout` | Ran too long | Yes |
| `survived` | All tests passed | Yes |
| `skipped_unevaluated` | Operand never evaluated by this test. Reserved: no run reports it yet | No |
| `compile_error` | Didn't compile | No |
| `rejected_by_warning` | Valid code that a warning the build treats as an error rejects, such as `-Werror=parentheses` | No |
| `ignored` | Suppressed by `mutant_strain.toml` or `// mutate-off` | No |

Survivors are labeled `not_reached` (needs a new test input) or `not_detected` (needs a stronger assertion) when branch coverage is available.

A survivor is `not_reached` when a branch of its line was not taken and the line has more decisions than branches
that ran both ways. The decisions are read from the source: `if`, `while`, `for`, `switch`, `?`, `&&`, `||` and the
call of an assertion macro. They are counted because a sanitizer checks with branches too, and no test that passes
takes the failing side of a check: with Clang and UBSan every signed `+` and every read through a pointer has one.
On tinyxml2 and zlib, built with the sanitizers by GCC 15 and by Clang 24, 94% to 100% of the lines that get
`not_reached` have a branch of the code that no test takes, and 84% to 95% of the lines with such a branch get it.
The rest is `not_detected`: a decision inside a macro that is no assertion, a condition whose operator is on
another line than its branch, and a `switch` of which several cases ran.

Mutation score = detected ÷ (detected + survived), where detected is every state above `survived` in the table. When
mutants lie in the calls of assertion macros, the summary gives a second score, which leaves those mutants out.

## Safety nets

A mutant can break the code in a way no assertion looks at: read past a buffer, overflow, leave a variable
uninitialized. The safety nets are the build settings that turn such a mutant into a failing test, or that keep the
coverage honest. mutant_strain checks the build folder for each before it mutates anything:

| Net | Holds when | Default |
| --- | --- | --- |
| `asan` | Every translation unit is built with `-fsanitize=address` | `error` |
| `ubsan` | Every translation unit is built with `-fsanitize=undefined` | `error` |
| `stdlib_assertions` | Every C++ translation unit has `-D_GLIBCXX_ASSERTIONS` (libstdc++) or `-D_LIBCPP_HARDENING_MODE=...` (libc++) | `error` |
| `auto_var_init` | Every translation unit has `-ftrivial-auto-var-init=pattern` | `error` |
| `ndebug` | No translation unit defines `NDEBUG`, which compiles out every `assert()` | `error` |
| `optimization` | The build is `-O0` or `-Og`: above that, gcov attributes lines inaccurately | `warn` |
| `partial_coverage` | Every translation unit of the project is built with `--coverage` | `warn` |
| `unity_build` | `CMAKE_UNITY_BUILD` is off: a unity build recompiles a whole batch of files for each mutant | `warn` |
| `lto` | Link-time optimization is off: it reruns the optimizer at every mutant's link | `warn` |

A net that does not hold stops the run at level `error`, is reported at `warn`, and is passed over at `ignore`. Set the
level of one net in [`mutant_strain.toml`](#configuration), or of all of them at once on the command line:

```sh
mutant_strain run --safety-nets=warn
```

## CLI reference

`mutant_strain --version` prints the version. `mutant_strain run` takes:

<!-- options: written by tools/readme_options.py -->
| Option | Default | Description |
| --- | --- | --- |
| `--version` |  | Show the version, and the commit of a copy from git |
| `--build-dir BUILD_DIR` | `.` | CMake build folder |
| `-R REGEX` |  | Include tests by regex, as in ctest |
| `-E REGEX` |  | Exclude tests by regex, as in ctest |
| `--since REF` |  | Mutate only lines changed since a git ref |
| `--strategy {per-test,per-mutant}` | `per-mutant` | Per-mutant (build each mutant once and run the tests that cover it until one detects it) or per-test (build each mutant again for each test, which shows every test that detects it) |
| `-j N`, `--jobs N` | `1` | Run up to N of the tests covering a mutant at once; not with --strategy per-test |
| `--skip-killed` |  | With --strategy per-test, skip mutants an earlier test already killed; a test that was not given every mutant then has no score of its own |
| `--order {effectiveness,cost,source}` | `effectiveness` | Effectiveness (the classes whose survivors most often show a gap in the tests first, and the cheapest mutants first within a rank), cost (the cheapest mutants first: those that rebuild the fewest translation units, then those with the fastest tests) or source (by file and offset) |
| `--compile-time` |  | Also mutate constexpr and consteval code no test executes, in every file a test program is compiled from; a failed static_assert kills the mutant |
| `--no-build-cache` |  | Forget mutants earlier runs at this commit found to break the build, and do not remember new ones |
| `--engine {auto,cppcheck,tree-sitter,lexer}` | `auto` | Mutation engine: auto (tree-sitter when it is installed, the lexer otherwise), cppcheck, tree-sitter or lexer |
| `--coverage {auto,gcov}` | `auto` | Coverage backend: gcov, which is also what auto picks; a Clang build needs a gcov that runs llvm-cov gcov |
| `--ui {auto,live,log,json}` | `auto` | Console output: auto (live progress and color on a terminal), live (full-screen TUI; needs mutant_strain[ui]), log (plain lines) or json (events) |
| `--safety-nets {error,warn,ignore}` |  | One level for every safety net, in place of its default and of what mutant_strain.toml says |
| `--threshold PERCENT` |  | Exit non-zero below this score |
| `--strict` |  | Abort if any test is excluded |
| `--max-per-line N` |  | Cap mutants per source line, keeping those of the most effective classes |
| `--resume` |  | Continue an interrupted run |
| `--all` |  | Show every survivor, not just the top actions |
| `--report-dir REPORT_DIR` | `mutant_strain-report` | Where reports are written |
<!-- options: end -->

## Configuration

`mutant_strain.toml`, in the root of the source tree. Every key is optional, and a key mutant_strain does not know is an
error.

```toml
# mutant_strain.toml
exclude = ["tests/**", "third_party/**"]
not_test_code = ["src/app/**"]
not_vendored = ["src/contrib/graph*"]
arid = ["LOG_*", "spdlog::*"]
assertions = ["assert", "*ASSERT*", "MY_VERIFY"]
operators = ["ror", "lcr", "aor", "asr"]

[safety_nets]
stdlib_assertions = "ignore"
auto_var_init = "warn"

[ignore]
mutants = ["a1b2c3d4"]   # equivalent mutants, by ID
```

`exclude` names the files that are never mutated, as paths from the root of the source tree with `*` wildcards.

The sources of a program that a test runs are test code: they are not mutated, and the run says which files it set aside for that reason. So is a header that sits beside the sources of a test program, in a folder that holds no other target's sources, when nothing but test programs includes it. That is right for a test program and wrong for an application that the tests start, as in `add_test(NAME help COMMAND app --help)`. `not_test_code` names the files to mutate all the same.

Code that a project bundles is mutated like its own, and a survivor there says nothing about the project's tests. When mutants are in a folder whose name says third-party code, such as `third_party`, `vendor`, `contrib` or `googletest-1.16.0`, mutant_strain warns before it builds the first of them, with the share of the mutants and the `exclude` line that skips the folder. `not_vendored` names the files in such a folder that are the project's own, and ends the warning for them.

`arid` names functions and macros whose calls are not worth mutating, such as logging. A pattern suppresses the operators between the parentheses of a matching call, and what is streamed into it with `<<` up to the end of the statement; the rest of the line is still mutated.

`assertions` names the assertion macros, whose mutants are [reported apart](#quick-start). Without the key these
patterns are used: `assert`, `Assert`, `*ASSERT*`, `CHECK`, `DCHECK`, `*_CHECK`, `*_DCHECK`, `Expects`, `Ensures`,
`*_EXPECTS` and `*_ENSURES`. The key replaces them, so list the ones to keep with your own, and `assertions = []`
reports no mutant apart. A name that `arid` matches as well is not mutated at all.

`operators` names the [classes of operators](#what-is-mutated) that are mutated. Without the key all of them are:
`ror`, `lcr`, `aor`, `asr`, `bor`, `sor`, `bsr`, `uor`, `uod`, `rvr` and `sdl`. A project that compares its score with an earlier
one lists the classes that the earlier run had.

`[safety_nets]` sets the level of single [safety nets](#safety-nets); `--safety-nets` on the command line overrides the whole table.

`[ignore]` lists mutants by the ID that the console and the reports give each one.

To suppress every mutant on a line, add `// mutate-off` to it.

## Reports

Written to `mutant_strain-report/` in the current folder, or to the folder `--report-dir` names:

- `index.html`: a browsable report, with each source annotated
- `summary.md`: the score, the files and the survivors, for a CI job summary or a pull request comment
- `report.json`: full results, in the mutation-testing-elements schema, plus a `patterns` array: each group of
  survivors with its kind, file, advice and mutant IDs, and the hotspots with `"primary": false`
- `events.jsonl`: every event of the run
- compiler-style warnings on the console (`file:line:col: warning: survived [ror]`), clickable in editors

## CI

mutant_strain's exit status is what a CI job should fail on:

- **Non-zero when nothing was tested:** without `--since`, mutant_strain exits non-zero when no mutant was generated,
  because a run that mutated nothing tested nothing.
- **Non-zero below `--threshold`.**
- **`--since` with nothing to mutate passes:** a change that touches no line the tests run has nothing to test. The
  summary then starts with **Nothing was mutation tested** and gives the reason, so the result can't be mistaken for a
  clean one.

**Pipes hide the exit status unless the step says `shell: bash`.** Without a `shell:` key, GitHub Actions runs
`bash -e`, without `pipefail`, so `mutant_strain run … | tee mutation.log` returns the status of `tee` and the step
passes whatever mutant_strain found. With `shell: bash`, GitHub adds `-o pipefail`.

This job tests the lines a pull request changes, puts the summary on the run's page and keeps the full report:

```yaml
name: Mutation testing
on: pull_request

jobs:
  mutation-testing:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
        with:
          fetch-depth: 0 # --since needs the base branch
      - uses: actions/setup-python@v6
        with:
          python-version: "3.13"
      - name: Install
        run: |
          sudo apt-get update && sudo apt-get install -y ninja-build
          pip install "mutant_strain[tree-sitter] @ git+https://github.com/cpp-best-practices/mutant_strain"
      - name: Configure a build for mutant_strain
        run: |
          cmake -S . -B build-mutation -G Ninja \
            -DCMAKE_BUILD_TYPE=Debug \
            -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
            -DCMAKE_CXX_FLAGS="--coverage -fsanitize=address,undefined -fno-omit-frame-pointer -D_GLIBCXX_ASSERTIONS -ftrivial-auto-var-init=pattern" \
            -DCMAKE_EXE_LINKER_FLAGS="--coverage -fsanitize=address,undefined"
          cmake --build build-mutation
      - name: Mutation test
        shell: bash # adds -o pipefail, so the step fails when mutant_strain does, even through tee
        run: |
          mutant_strain run --build-dir build-mutation --ui log --since "origin/${{ github.base_ref }}" --threshold 80 \
            | tee mutation.log
      - name: Job summary
        if: always()
        shell: bash
        run: |
          if [ -f mutant_strain-report/summary.md ]; then cat mutant_strain-report/summary.md >> "$GITHUB_STEP_SUMMARY"; fi
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: mutant_strain-report
          path: |
            mutant_strain-report/
            mutation.log
```

To test everything instead, on a schedule or on pushes to `main`, drop `--since`: the job then also fails when no
mutant was generated.

## Pluggable backends

| Part | Options |
| --- | --- |
| Mutation engine | `tree-sitter`, `lexer`, `cppcheck` |
| Coverage | `gcov`: GCC's own, or `llvm-cov gcov` for Clang |
| Strategy | `per-test`, `per-mutant` |
| UI | `live`, `log`, `json` |

## Limitations

- Tests must be deterministic.
- Every mutant costs a build. A mutant in a header rebuilds every file that includes it, so the mutants of widely
  included headers are slow. They run last, and the plan says what they cost before the first mutant is built, as in
  `include/a.hpp: 46 mutants on 30 lines, each rebuilds 22 translation units`: a header to `exclude`, or to leave
  for a run overnight.
- Builds run one at a time. `-j` only runs the tests of one mutant in parallel.
- Only the operators and the statements in [What is mutated](#what-is-mutated) are mutated: no constants, and no
  returned value whose type is not read.
- The engines know few types or none, so part of the mutants does not compile; they cost a compile each and are
  reported as `compile_error`.
- Code vendored into the source tree is mutated like the project's own unless `exclude` names it. mutant_strain warns
  only when the name of a folder gives it away.
- Coverage is read with gcov only: Clang's source-based coverage is not read, and MSVC is not supported.

## Roadmap

- [x] GCC + gcov, cppcheck/lexer engines, per-test strategy, log/json/live UI
- [x] Clang through `llvm-cov gcov`, tree-sitter engine
- [x] per-mutant strategy, with the tests of a mutant run in parallel
- [x] Mutation of code that only the compiler evaluates
- [ ] Condition/region coverage to skip unevaluated operands
- [ ] Equivalent-mutant detection by comparing object files
- [ ] Mutant schemata (no rebuild per mutant)

## Contributing

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e '.[ui]' pytest setuptools
pytest
```

`pytest` is not a dependency of the package, and the tests that build the package need `setuptools`. The `ui` extra is
for the tests of the live TUI, which are skipped without it, as those of the optional engines are without `cppcheck`
or the `tree-sitter` extra. The end-to-end tests configure and mutate a small CMake project, so they need `cmake`,
`ctest`, `g++`, `gcov` and `git`, and are skipped where one is missing.

CI runs more than the tests: formatting and lint (`ruff`), types (`mypy --strict`), a coverage threshold, function size
limits (`lizard`), copy-paste detection, a fuzz target, and mutation testing of the functions a pull request changes.
`.github/workflows/ci.yml` has each command, and `requirements-ci.txt` pins the tools. The tests on Ubuntu and the
coverage run have `cppcheck` from Ubuntu's package, and two jobs build the oldest and the newest version that the
engine supports and run the tests with each; the tests on macOS skip those that need `cppcheck`.

The code is in `mutant_strain/`: `cli.py` reads the options, `runner.py` drives a run, `mutators.py` and the three
`*_engine.py` files find the mutants, `build.py`, `ctest.py` and `coverage.py` run the tools, and `report.py`,
`console.py` and `tui.py` show the results. `CLAUDE.md` says how to check a change to the live TUI by looking at it.

When an option changes, `python tools/readme_options.py --write` rewrites the table in this file, and a test fails
until it has.

The project has one name, spelled one way: the distribution, the command, the Python package and the repository are all
`mutant_strain`, and the settings file and the folders a run writes are named after it. To change it everywhere at once,
run `python tools/rename_project.py <new name>`, which also lists what is left to do by hand, such as renaming the
repository. `tests/test_name.py` fails when a file spells the name another way or holds a name the project had before.

## License

[The Unlicense](LICENSE.txt): public domain, with no conditions.
