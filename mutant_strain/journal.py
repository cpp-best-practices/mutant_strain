"""Crash-safe source mutation: the original is journaled before a file is touched."""

import base64
import hashlib
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path


def _nothing(path: Path) -> None:
    pass


class Journal:
    """Calls `after_write` with every source it has written, so the caller can order the write after a build."""

    def __init__(self, directory: Path, after_write: Callable[[Path], None] = _nothing) -> None:
        self.directory = directory
        self.after_write = after_write

    def recover(self) -> list[Path]:
        if not self.directory.is_dir():
            return []
        restored: list[Path] = []
        for entry in sorted(self.directory.glob("*.json")):
            record = json.loads(entry.read_text())
            path = Path(record["path"])
            path.write_bytes(base64.b64decode(record["original"]))
            entry.unlink()
            restored.append(path)
        return restored

    @contextmanager
    def mutated(self, path: Path, content: bytes) -> Iterator[None]:
        original = path.read_bytes()
        entry = self._record(path, original)
        try:
            self._write(path, content)
            yield
        finally:
            self._restore(path, original, entry)

    def _restore(self, path: Path, original: bytes, entry: Path) -> None:
        """Puts `original` back however often an interrupt cuts the attempt short, then passes the last one on.

        `after_write` can wait, up to a second in a run. An interrupt that arrives meanwhile (a second Ctrl-C, the
        second signal of `timeout`, or the first one when the mutant had just been judged) must not leave the
        mutant in the source tree.
        """
        interrupt: KeyboardInterrupt | None = None
        while True:
            try:
                self._write(path, original)
                entry.unlink(missing_ok=True)
                break
            except KeyboardInterrupt as again:
                interrupt = again
        if interrupt is not None:
            raise interrupt

    def _write(self, path: Path, content: bytes) -> None:
        path.write_bytes(content)
        self.after_write(path)

    def _record(self, path: Path, original: bytes) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        resolved = str(path.resolve())
        entry = self.directory / f"{hashlib.sha1(resolved.encode(), usedforsecurity=False).hexdigest()}.json"
        temporary = entry.with_suffix(".tmp")
        temporary.write_text(json.dumps({"path": resolved, "original": base64.b64encode(original).decode()}))
        os.replace(temporary, entry)
        return entry
