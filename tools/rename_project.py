"""Gives the project another name, everywhere at once.

    python tools/rename_project.py <new name>

The project has one name, spelled one way: the Python package, the distribution on PyPI, the command and the
repository on GitHub are all called what `[project] name` in pyproject.toml says, and whatever a run reads and
writes is named after it. So a rename is every occurrence of that one word, in the content and in the path of every
file git tracks, replaced by another. `tests/test_name.py` keeps the tree in the state where that is enough.

Run it from the root of a checkout with nothing uncommitted. It stages the result and commits nothing.
"""

import argparse
import keyword
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

# What works as a package to import, as a command and as a distribution alike.
USABLE = re.compile(r"[a-z][a-z0-9_]*")
# The names the project had before, one to a line, so that a test can find what still uses one.
FORMER_NAMES = "tools/former_names.txt"
# A picture can show the name without holding the word, as a screenshot does.
PICTURES = frozenset({".gif", ".ico", ".jpeg", ".jpg", ".png", ".webp"})


@dataclass(slots=True)
class Renamed:
    """What a rename did."""

    old: str
    new: str
    moved: list[tuple[str, str]] = field(default_factory=list)
    rewritten: list[str] = field(default_factory=list)
    # Files that may still show the old name and cannot be read as text: one that carried it, and every picture.
    not_text: list[str] = field(default_factory=list)


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True).stdout


def tracked(root: Path) -> list[str]:
    return [name for name in _git(root, "ls-files", "-z").split("\0") if name and (root / name).is_file()]


def text_of(path: Path) -> str | None:
    """What `path` says, or None for a file that is not text."""
    content = path.read_bytes()
    if b"\0" in content:
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


def current_name(root: Path) -> str:
    return str(tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["name"])


def _holder(root: Path, name: str) -> str | None:
    """The first tracked file that already has `name` in its path or in its text."""
    for file in tracked(root):
        if file != FORMER_NAMES and (name in file or name in (text_of(root / file) or "")):
            return file
    return None


def refusal(root: Path, new: str) -> str | None:
    """Why the project cannot take the name `new`; None when it can."""
    old = current_name(root)
    if not USABLE.fullmatch(new) or keyword.iskeyword(new):
        return (
            f"{new!r} cannot name the package, the command and the distribution alike: use lower-case letters, "
            "digits and underscores, with a letter first"
        )
    if new == old:
        return f"the project is already named {old}"
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        return (
            "the working tree has changes that are not committed: commit them first, so that the rename can be "
            "looked at, and undone, by itself"
        )
    holder = _holder(root, new)
    if holder is not None:
        return f"{new} already occurs in {holder}: a later rename could not tell the project's name from it"
    return None


def moves(paths: Iterable[str], old: str, new: str) -> list[tuple[str, str]]:
    """The outermost file or folder of each path that carries `old`, and where it goes."""
    found: dict[str, str] = {}
    for path in paths:
        parts = path.split("/")
        for index, part in enumerate(parts):
            if old in part:
                found["/".join(parts[: index + 1])] = "/".join([*parts[:index], part.replace(old, new)])
                break
    return sorted(found.items())


def _move(root: Path, old: str, new: str) -> Iterator[tuple[str, str]]:
    # A folder moves whole, with what git does not track in it. What carries the name inside it is next in turn.
    while pending := moves(tracked(root), old, new):
        for source, target in pending:
            _git(root, "mv", source, target)
            yield source, target


def _rewrite(root: Path, done: Renamed) -> None:
    for file in tracked(root):
        if file == FORMER_NAMES:
            continue
        text = text_of(root / file)
        if text is None:
            carried = done.new in file or done.old.encode() in (root / file).read_bytes()
            if carried or Path(file).suffix.lower() in PICTURES:
                done.not_text.append(file)
        elif done.old in text:
            (root / file).write_bytes(text.replace(done.old, done.new).encode("utf-8"))
            done.rewritten.append(file)


def _remember(root: Path, done: Renamed) -> None:
    path = root / FORMER_NAMES
    former = path.read_text(encoding="utf-8").split() if path.is_file() else []
    names = [name for name in former if name not in (done.old, done.new)]
    path.write_text("".join(f"{name}\n" for name in [*names, done.old]), encoding="utf-8")
    _git(root, "add", FORMER_NAMES)


def rename(root: Path, new: str) -> Renamed:
    """Renames the project in the checkout at `root` to `new` and stages the change."""
    problem = refusal(root, new)
    if problem is not None:
        raise ValueError(problem)
    done = Renamed(current_name(root), new)
    done.moved = sorted(_move(root, done.old, new))
    _rewrite(root, done)
    _remember(root, done)
    _git(root, "add", "--update")
    return done


def report(done: Renamed) -> str:
    lines = [
        f"{done.old} is now {done.new}: {len(done.rewritten)} files rewritten, "
        f"{len(done.moved)} files or folders moved. Nothing is committed.",
        "",
        "Look at it with `git diff --cached --find-renames`, then commit it, or undo it with `git reset --hard`.",
        "",
        "Left to do by hand:",
    ]
    if len(done.new) != len(done.old):
        lines.append("- Format the code again, because a name of another length moves where lines break: ruff format .")
    lines += [
        f"- Install it again, because the installed command is still {done.old}: pip install -e .",
        "- Rename the repository on GitHub, in its settings. GitHub forwards the old address.",
        f"- On PyPI a name belongs to its first upload: what was released as {done.old} stays there.",
    ]
    if done.not_text:
        lines.append("- These files are not text. Look at each one, and take again a picture that shows the old name:")
        lines.extend(f"    {file}" for file in done.not_text)
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="rename_project", description="Give the project another name.")
    parser.add_argument("name", help="the new name: lower-case letters, digits and underscores")
    new = parser.parse_args(argv).name
    try:
        done = rename(Path.cwd(), new)
    except ValueError as problem:
        print(f"rename_project: {problem}", file=sys.stderr)
        return 2
    print(report(done))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
