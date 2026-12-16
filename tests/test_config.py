import tempfile
import unittest
from pathlib import Path

from mutant_strain.config import CONFIG_FILE, DEFAULT_ASSERTIONS, Config, load_config

SETTINGS = """\
exclude = ["tests/**", "third_party/**"]
not_test_code = ["src/app/**"]
arid = ["LOG_*", "spdlog::*"]
assertions = ["assert", "*ASSERT*", "MY_VERIFY"]
operators = ["ror", "lcr", "aor", "asr"]

[safety_nets]
asan = "error"
auto_var_init = "warn"

[ignore]
mutants = ["a1b2c3d4"]
"""


class LoadConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_missing_file_gives_defaults(self) -> None:
        self.assertEqual(load_config(self.root), Config())

    def test_readme_example(self) -> None:
        (self.root / "mutant_strain.toml").write_text(SETTINGS)
        self.assertEqual(
            load_config(self.root),
            Config(
                exclude=("tests/**", "third_party/**"),
                not_test_code=("src/app/**",),
                arid=("LOG_*", "spdlog::*"),
                assertions=("assert", "*ASSERT*", "MY_VERIFY"),
                operators=("ror", "lcr", "aor", "asr"),
                safety_nets={"asan": "error", "auto_var_init": "warn"},
                ignored_mutants=frozenset({"a1b2c3d4"}),
            ),
        )

    def test_unknown_key_is_rejected(self) -> None:
        (self.root / "mutant_strain.toml").write_text('exlude = ["tests/**"]\n')
        with self.assertRaisesRegex(ValueError, "exlude"):
            load_config(self.root)

    def test_every_unknown_key_is_named(self) -> None:
        (self.root / "mutant_strain.toml").write_text('exlude = ["tests/**"]\narrid = ["LOG_*"]\n')
        with self.assertRaisesRegex(ValueError, r"mutant_strain\.toml: unknown key\(s\): arrid, exlude$"):
            load_config(self.root)

    def test_a_key_that_is_left_out_keeps_its_default(self) -> None:
        (self.root / "mutant_strain.toml").write_text('arid = ["LOG_*"]\n')
        self.assertEqual(load_config(self.root), Config(arid=("LOG_*",)))

    def test_the_usual_assertion_macros_are_known_without_a_key(self) -> None:
        self.assertEqual(Config().assertions, DEFAULT_ASSERTIONS)
        (self.root / "mutant_strain.toml").write_text('arid = ["LOG_*"]\n')
        self.assertEqual(load_config(self.root).assertions, DEFAULT_ASSERTIONS)

    def test_the_assertions_key_replaces_the_patterns_and_may_leave_none(self) -> None:
        (self.root / "mutant_strain.toml").write_text('assertions = ["MY_VERIFY"]\n')
        self.assertEqual(load_config(self.root).assertions, ("MY_VERIFY",))
        (self.root / "mutant_strain.toml").write_text("assertions = []\n")
        self.assertEqual(load_config(self.root).assertions, ())


class OperatorsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_every_class_of_operators_is_mutated_without_a_key(self) -> None:
        self.assertEqual(
            Config().operators, ("ror", "lcr", "aor", "asr", "bor", "sor", "bsr", "uor", "uod", "rvr", "sdl")
        )
        (self.root / "mutant_strain.toml").write_text('arid = ["LOG_*"]\n')
        self.assertEqual(
            load_config(self.root).operators,
            ("ror", "lcr", "aor", "asr", "bor", "sor", "bsr", "uor", "uod", "rvr", "sdl"),
        )

    def test_the_key_names_the_classes_that_are_mutated(self) -> None:
        (self.root / "mutant_strain.toml").write_text('operators = ["bor", "ror"]\n')
        self.assertEqual(load_config(self.root).operators, ("bor", "ror"))

    def test_a_class_that_does_not_exist_is_rejected_with_the_ones_that_do(self) -> None:
        (self.root / "mutant_strain.toml").write_text('operators = ["ror", "shift", "bitwise"]\n')
        with self.assertRaises(ValueError) as refused:
            load_config(self.root)
        self.assertEqual(
            str(refused.exception),
            "mutant_strain.toml: unknown operator class(es): bitwise, shift; the classes are ror, lcr, aor, asr, "
            "bor, sor, bsr, uor, uod, rvr, sdl",
        )


class ExcludeTest(unittest.TestCase):
    def test_globs_match_relative_paths(self) -> None:
        config = Config(exclude=("tests/**", "third_party/**"))
        self.assertTrue(config.is_excluded("tests/unit/a.cpp"))
        self.assertTrue(config.is_excluded("third_party/x.hpp"))
        self.assertFalse(config.is_excluded("src/tests.cpp"))


class NotTestCodeTest(unittest.TestCase):
    def test_globs_match_relative_paths(self) -> None:
        config = Config(not_test_code=("src/app/**", "tools/main.cpp"))
        self.assertTrue(config.is_not_test_code("src/app/main.cpp"))
        self.assertTrue(config.is_not_test_code("tools/main.cpp"))
        self.assertFalse(config.is_not_test_code("tests/app/main.cpp"))

    def test_nothing_is_named_by_default(self) -> None:
        self.assertFalse(Config().is_not_test_code("src/app/main.cpp"))


class NotVendoredTest(unittest.TestCase):
    def test_globs_match_relative_paths(self) -> None:
        config = Config(not_vendored=("contrib/**",))
        self.assertTrue(config.is_not_vendored("contrib/filters/blur.cpp"))
        self.assertFalse(config.is_not_vendored("third_party/fmt/format.h"))

    def test_nothing_is_named_by_default(self) -> None:
        self.assertFalse(Config().is_not_vendored("contrib/filters/blur.cpp"))

    def test_the_key_is_read_from_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / CONFIG_FILE).write_text('not_vendored = ["contrib/**"]\n')

            self.assertEqual(load_config(Path(folder)).not_vendored, ("contrib/**",))


if __name__ == "__main__":
    unittest.main()
