"""For the tests of the scripts in tools/: loads one as a module, and makes the small repositories they work on."""

import importlib.util
import subprocess
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

from mutant_strain.replacements import OPERATOR_CLASSES, STATEMENT_CLASSES

TOOLS = Path(__file__).resolve().parent.parent / "tools"
# The classes of the operators, without those of statements: for the tests of what the engines read.
OPERATORS_ONLY = tuple(operator for operator in OPERATOR_CLASSES if operator not in STATEMENT_CLASSES)


def load_tool(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(repository: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.com")
    command = ["git", "-C", str(repository), *identity, *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def commit(repository: Path, files: Mapping[str, str | bytes | None]) -> str:
    """Commits `files` (None deletes one) and returns the commit."""
    for name, content in files.items():
        path = repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            path.unlink(missing_ok=True)
        elif isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", "change")
    return git(repository, "rev-parse", "HEAD")
