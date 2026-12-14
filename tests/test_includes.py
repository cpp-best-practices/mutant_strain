import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mutant_strain.build import Target
from mutant_strain.includes import compiled_from, files_by_target, headers_of_test_programs, make_rules, ninja_deps

NINJA_DEPS = """CMakeFiles/sample.dir/src/sample.cpp.o: #deps 3, deps mtime 1797158565468410478 (VALID)
    /project/src/sample.cpp
    /usr/include/stdc-predef.h
    /project/include/sample.hpp

tests/CMakeFiles/sample_tests.dir/sample_tests.cpp.o: #deps 2, deps mtime 1797158478424893324 (STALE)
    /project/tests/sample_tests.cpp
    ../relative/to/the/build.hpp

"""
DEPFILE = """CMakeFiles/sample.dir/src/sample.cpp.o: \\
 /project/src/sample.cpp \\
 /usr/include/stdc-predef.h \\
 /project/include/with\\ space.hpp
"""
# What `-MP` adds: a rule without prerequisites for each header, so that make does not fail when one is deleted.
DEPFILE_WITH_PHONY_RULES = """a.o: /project/a.cpp /project/a.hpp
/project/a.hpp:
"""


class NinjaDepsTest(unittest.TestCase):
    def test_each_output_is_listed_with_the_files_it_was_built_from(self) -> None:
        self.assertEqual(
            ninja_deps(NINJA_DEPS),
            {
                "CMakeFiles/sample.dir/src/sample.cpp.o": [
                    "/project/src/sample.cpp",
                    "/usr/include/stdc-predef.h",
                    "/project/include/sample.hpp",
                ],
                "tests/CMakeFiles/sample_tests.dir/sample_tests.cpp.o": [
                    "/project/tests/sample_tests.cpp",
                    "../relative/to/the/build.hpp",
                ],
            },
        )

    def test_an_empty_log_lists_nothing(self) -> None:
        self.assertEqual(ninja_deps(""), {})

    def test_a_file_listed_before_the_first_output_belongs_to_none(self) -> None:
        self.assertEqual(
            ninja_deps("    /stray/file.hpp\nout.o: #deps 1, deps mtime 1 (VALID)\n    /project/a.cpp\n"),
            {"out.o": ["/project/a.cpp"]},
        )

    def test_an_indented_line_is_a_file_even_when_its_name_reads_like_an_output(self) -> None:
        self.assertEqual(
            ninja_deps("out.o: #deps 1, deps mtime 1 (VALID)\n    /project/odd: #deps 2\n"),
            {"out.o": ["/project/odd: #deps 2"]},
        )


class MakeRulesTest(unittest.TestCase):
    def test_a_rule_runs_over_continued_lines_and_a_name_can_hold_an_escaped_space(self) -> None:
        self.assertEqual(
            make_rules(DEPFILE),
            {
                "CMakeFiles/sample.dir/src/sample.cpp.o": [
                    "/project/src/sample.cpp",
                    "/usr/include/stdc-predef.h",
                    "/project/include/with space.hpp",
                ]
            },
        )

    def test_a_rule_without_prerequisites_lists_none(self) -> None:
        self.assertEqual(
            make_rules(DEPFILE_WITH_PHONY_RULES), {"a.o": ["/project/a.cpp", "/project/a.hpp"], "/project/a.hpp": []}
        )

    def test_text_that_holds_no_rule_lists_nothing(self) -> None:
        self.assertEqual(make_rules("\n# no rule here: only a comment\n"), {})

    def test_a_colon_inside_a_name_such_as_that_of_a_drive_does_not_end_the_target(self) -> None:
        self.assertEqual(
            make_rules("C:/build/a.o: C:/project/a.cpp C:/project/a.hpp\nC:/project/a.hpp:\n"),
            {"C:/build/a.o": ["C:/project/a.cpp", "C:/project/a.hpp"], "C:/project/a.hpp": []},
        )

    def test_the_target_ends_at_the_first_colon_that_a_space_follows(self) -> None:
        self.assertEqual(
            make_rules("a.o: /project/a.cpp /project/b: c.hpp\n"), {"a.o": ["/project/a.cpp", "/project/b:", "c.hpp"]}
        )


class CompiledFromTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.build = Path(self._tmp.name).resolve() / "build"
        self.build.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a_makefile_build_keeps_the_record_beside_each_object_file(self) -> None:
        folder = self.build / "tests" / "CMakeFiles" / "sample_tests.dir"
        folder.mkdir(parents=True)
        # The rule names the object as the compiler was told to, from the folder make ran it in.
        (folder / "sample_tests.cpp.o.d").write_text(
            "CMakeFiles/sample_tests.dir/sample_tests.cpp.o: /project/tests/sample_tests.cpp /project/tests/util.hpp\n"
        )
        (folder / "link.d").write_text("sample_tests: /usr/lib/libc.so\n")

        self.assertEqual(
            compiled_from(self.build, {"CMAKE_GENERATOR": "Unix Makefiles"}),
            {
                folder / "sample_tests.cpp.o": frozenset(
                    {Path("/project/tests/sample_tests.cpp"), Path("/project/tests/util.hpp")}
                )
            },
        )

    def a_ninja_that_lists(self, deps: str) -> Path:
        """A program to run as Ninja, which prints `deps` as the dependency log of the folder it is sent to."""
        ninja = Path(self._tmp.name) / "ninja"
        ninja.write_text(f"#!/bin/sh\ncd \"$2\" && cat <<'END'\n{deps}END\n")
        ninja.chmod(0o755)
        return ninja

    def test_a_ninja_build_is_asked_for_its_dependency_log(self) -> None:
        ninja = self.a_ninja_that_lists(NINJA_DEPS)

        compiled = compiled_from(self.build, {"CMAKE_GENERATOR": "Ninja", "CMAKE_MAKE_PROGRAM": str(ninja)})

        self.assertEqual(
            compiled[self.build / "CMakeFiles" / "sample.dir" / "src" / "sample.cpp.o"],
            frozenset(
                {
                    Path("/project/src/sample.cpp"),
                    Path("/usr/include/stdc-predef.h"),
                    Path("/project/include/sample.hpp"),
                }
            ),
        )
        # A name that is not absolute is relative to the build folder, where Ninja runs every command.
        self.assertIn(
            (self.build.parent / "relative/to/the/build.hpp"),
            compiled[self.build / "tests" / "CMakeFiles" / "sample_tests.dir" / "sample_tests.cpp.o"],
        )

    def test_a_ninja_build_that_does_not_say_where_its_ninja_is_asks_the_one_on_the_path(self) -> None:
        ninja = self.a_ninja_that_lists("a.cpp.o: #deps 1, deps mtime 1 (VALID)\n    /project/a.cpp\n\n")
        path = os.pathsep.join([str(ninja.parent), os.environ["PATH"]])

        with mock.patch.dict(os.environ, {"PATH": path}):
            compiled = compiled_from(self.build, {"CMAKE_GENERATOR": "Ninja"})

        self.assertEqual(compiled, {self.build / "a.cpp.o": frozenset({Path("/project/a.cpp")})})

    def test_a_record_without_a_rule_or_with_a_name_that_is_not_utf8_is_read_all_the_same(self) -> None:
        folder = self.build / "CMakeFiles" / "sample.dir"
        folder.mkdir(parents=True)
        (folder / "empty.cpp.o.d").write_text("")
        (folder / "odd.cpp.o.d").write_bytes(b"odd.cpp.o: /project/odd.cpp /project/caf\xe9.hpp\n")

        compiled = compiled_from(self.build, {"CMAKE_GENERATOR": "Unix Makefiles"})

        self.assertEqual(compiled[folder / "empty.cpp.o"], frozenset())
        self.assertIn(Path("/project/odd.cpp"), compiled[folder / "odd.cpp.o"])

    def test_the_object_files_are_named_by_where_the_build_folder_really_is(self) -> None:
        folder = self.build / "CMakeFiles" / "sample.dir"
        folder.mkdir(parents=True)
        (folder / "sample.cpp.o.d").write_text("sample.cpp.o: /project/sample.cpp\n")
        link = Path(self._tmp.name) / "link"
        link.symlink_to(self.build)

        self.assertEqual(list(compiled_from(link, {})), [folder / "sample.cpp.o"])

    def test_a_ninja_that_does_not_run_records_nothing(self) -> None:
        missing = {"CMAKE_GENERATOR": "Ninja", "CMAKE_MAKE_PROGRAM": str(self.build / "no-such-ninja")}
        failing = Path(self._tmp.name) / "failing"
        failing.write_text("#!/bin/sh\necho 'a.o: #deps 1'\necho '    /project/a.cpp'\nexit 1\n")
        failing.chmod(0o755)

        self.assertEqual(compiled_from(self.build, missing), {})
        self.assertEqual(
            compiled_from(self.build, {"CMAKE_GENERATOR": "Ninja", "CMAKE_MAKE_PROGRAM": str(failing)}), {}
        )


class FilesByTargetTest(unittest.TestCase):
    def test_a_target_is_compiled_from_what_the_objects_in_its_folder_are(self) -> None:
        library = Target("sample", frozenset(), Path("/build/CMakeFiles/sample.dir"))
        tests = Target("sample_tests", frozenset(), Path("/build/CMakeFiles/sample_tests.dir"))
        header_only = Target("interface", frozenset(), Path("/build/CMakeFiles/interface.dir"))
        compiled = {
            Path("/build/CMakeFiles/sample.dir/src/sample.cpp.o"): frozenset({Path("/p/sample.cpp"), Path("/p/s.hpp")}),
            Path("/build/CMakeFiles/sample.dir/src/other.cpp.o"): frozenset({Path("/p/other.cpp")}),
            Path("/build/CMakeFiles/sample_tests.dir/t.cpp.o"): frozenset({Path("/p/t.cpp"), Path("/p/s.hpp")}),
            Path("/build/CMakeFiles/sample_tests.dir.other/t.cpp.o"): frozenset({Path("/p/elsewhere.cpp")}),
        }

        self.assertEqual(
            files_by_target([library, tests, header_only], compiled),
            {
                "sample": frozenset({Path("/p/sample.cpp"), Path("/p/s.hpp"), Path("/p/other.cpp")}),
                "sample_tests": frozenset({Path("/p/t.cpp"), Path("/p/s.hpp")}),
                "interface": frozenset(),
            },
        )


def target(name: str, *sources: str) -> Target:
    return Target(name, frozenset(Path(source) for source in sources))


def paths(*names: str) -> frozenset[Path]:
    return frozenset(Path(name) for name in names)


class HeadersOfTestProgramsTest(unittest.TestCase):
    """A project in /p: a library in src, and the test program `unit` in test."""

    LIBRARY = target("library", "/p/src/library.cpp")
    UNIT = target("unit", "/p/test/unit.cpp")

    def headers(self, files: dict[str, frozenset[Path]], *more: Target) -> frozenset[Path]:
        targets = {each.name: each for each in (self.LIBRARY, self.UNIT, *more)}
        return headers_of_test_programs(targets, {"unit", "other_unit"}, files, Path("/p"))

    def test_a_header_beside_the_sources_of_a_test_program_that_only_test_programs_include_is_one(self) -> None:
        files = {
            "library": paths("/p/src/library.cpp", "/p/include/library.hpp"),
            "unit": paths("/p/test/unit.cpp", "/p/test/checks.hpp", "/p/include/library.hpp", "/usr/include/stdio.h"),
        }

        self.assertEqual(self.headers(files), paths("/p/test/checks.hpp"))

    def test_a_header_from_another_folder_is_not_even_when_only_the_tests_include_it(self) -> None:
        # A library that is all headers has no translation unit of its own: only its tests include it.
        files = {"unit": paths("/p/test/unit.cpp", "/p/include/header_only.hpp", "/p/test/detail/deeper.hpp")}

        self.assertEqual(self.headers(files), frozenset())

    def test_a_header_that_a_target_which_is_no_test_program_includes_is_not(self) -> None:
        files = {
            "library": paths("/p/src/library.cpp", "/p/test/shared.hpp"),
            "unit": paths("/p/test/unit.cpp", "/p/test/shared.hpp"),
        }

        self.assertEqual(self.headers(files), frozenset())

    def test_a_folder_that_also_holds_the_sources_of_another_kind_of_target_has_none(self) -> None:
        # Code and its tests side by side: a header that only a test includes may well be the code under test.
        beside = target("beside", "/p/test/beside.cpp")
        files = {"unit": paths("/p/test/unit.cpp", "/p/test/checks.hpp"), "beside": paths("/p/test/beside.cpp")}

        self.assertEqual(self.headers(files, beside), frozenset())

    def test_the_top_folder_of_the_project_has_none(self) -> None:
        flat = target("unit", "/p/unit.cpp")
        files = {"unit": paths("/p/unit.cpp", "/p/single_header.hpp")}

        self.assertEqual(headers_of_test_programs({"unit": flat}, {"unit"}, files, Path("/p")), frozenset())

    def test_a_file_that_a_target_lists_as_a_source_is_no_header(self) -> None:
        other = target("other_unit", "/p/test/other_unit.cpp", "/p/test/listed.hpp")
        files = {
            "unit": paths("/p/test/unit.cpp", "/p/test/listed.hpp", "/p/test/other_unit.cpp"),
            "other_unit": paths("/p/test/other_unit.cpp", "/p/test/listed.hpp"),
        }

        self.assertEqual(self.headers(files, other), frozenset())

    def test_a_header_of_one_test_program_is_one_for_every_test_program_that_includes_it(self) -> None:
        other = target("other_unit", "/p/test/other/other_unit.cpp")
        files = {
            "unit": paths("/p/test/unit.cpp", "/p/test/checks.hpp"),
            "other_unit": paths("/p/test/other/other_unit.cpp", "/p/test/checks.hpp"),
        }

        self.assertEqual(self.headers(files, other), paths("/p/test/checks.hpp"))

    def test_a_build_that_recorded_nothing_has_none(self) -> None:
        self.assertEqual(self.headers({}), frozenset())


if __name__ == "__main__":
    unittest.main()
