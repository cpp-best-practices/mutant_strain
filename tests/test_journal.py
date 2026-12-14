import tempfile
import unittest
from unittest import mock
from pathlib import Path

from mutant_strain.journal import Journal


class JournalTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "a.cpp"
        self.source.write_bytes(b"int f() { return 1 + 2; }\n")
        self.journal = Journal(self.root / "journal")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_file_is_mutated_inside_and_restored_after(self) -> None:
        with self.journal.mutated(self.source, b"int f() { return 1 - 2; }\n"):
            self.assertEqual(self.source.read_bytes(), b"int f() { return 1 - 2; }\n")
            self.assertEqual(len(list((self.root / "journal").iterdir())), 1)
        self.assertEqual(self.source.read_bytes(), b"int f() { return 1 + 2; }\n")
        self.assertEqual(list((self.root / "journal").iterdir()), [])

    def test_file_is_restored_on_keyboard_interrupt(self) -> None:
        with self.assertRaises(KeyboardInterrupt):
            with self.journal.mutated(self.source, b"broken"):
                raise KeyboardInterrupt
        self.assertEqual(self.source.read_bytes(), b"int f() { return 1 + 2; }\n")

    def journal_interrupted_during_the_restore(self) -> Journal:
        """A journal whose second write, the one that restores the original, is interrupted the first time."""
        writes: list[None] = []

        def interrupt_the_restore_once(path: Path) -> None:
            writes.append(None)
            if len(writes) == 2:
                raise KeyboardInterrupt

        return Journal(self.root / "journal", interrupt_the_restore_once)

    def test_file_is_restored_when_the_restore_itself_is_interrupted(self) -> None:
        journal = self.journal_interrupted_during_the_restore()
        with self.assertRaises(KeyboardInterrupt):
            with journal.mutated(self.source, b"broken"):
                pass
        self.assertEqual(self.source.read_bytes(), b"int f() { return 1 + 2; }\n")
        self.assertEqual(list((self.root / "journal").iterdir()), [])

    def test_file_is_restored_on_a_second_keyboard_interrupt(self) -> None:
        # Ctrl-C twice, or `timeout`, which signals the process and then its whole group.
        journal = self.journal_interrupted_during_the_restore()
        with self.assertRaises(KeyboardInterrupt):
            with journal.mutated(self.source, b"broken"):
                raise KeyboardInterrupt
        self.assertEqual(self.source.read_bytes(), b"int f() { return 1 + 2; }\n")
        self.assertEqual(list((self.root / "journal").iterdir()), [])

    def test_an_interrupt_just_after_the_restore_is_passed_on(self) -> None:
        # The entry is gone already when the restore is done again, which is not a failure of its own.
        unlink = Path.unlink

        def interrupted_once_done(entry: Path, missing_ok: bool = False) -> None:
            existed = entry.exists()
            unlink(entry, missing_ok=missing_ok)
            if existed:
                raise KeyboardInterrupt

        with mock.patch.object(Path, "unlink", interrupted_once_done), self.assertRaises(KeyboardInterrupt):
            with self.journal.mutated(self.source, b"broken"):
                pass
        self.assertEqual(self.source.read_bytes(), b"int f() { return 1 + 2; }\n")
        self.assertEqual(list((self.root / "journal").iterdir()), [])

    def test_recover_restores_files_left_by_a_crashed_run(self) -> None:
        crashed = self.journal.mutated(self.source, b"left over")
        crashed.__enter__()
        self.assertEqual(self.source.read_bytes(), b"left over")

        restored = Journal(self.root / "journal").recover()

        self.assertEqual(restored, [self.source.resolve()])
        self.assertEqual(self.source.read_bytes(), b"int f() { return 1 + 2; }\n")
        self.assertEqual(list((self.root / "journal").iterdir()), [])

    def test_every_write_is_followed_by_a_call_with_the_source_it_wrote(self) -> None:
        written: list[tuple[Path, bytes]] = []
        journal = Journal(self.root / "journal", lambda path: written.append((path, path.read_bytes())))

        with journal.mutated(self.source, b"mutated"):
            pass

        self.assertEqual(written, [(self.source, b"mutated"), (self.source, b"int f() { return 1 + 2; }\n")])

    def test_recover_with_no_journal_is_a_no_op(self) -> None:
        self.assertEqual(Journal(self.root / "missing").recover(), [])


if __name__ == "__main__":
    unittest.main()
