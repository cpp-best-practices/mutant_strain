import os
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

from mutant_strain.build import (
    STAMP_POLL_SECONDS,
    BuildClock,
    CompileCommand,
    CompilationDatabase,
    CompilerIdentity,
    OtherPrograms,
    Target,
    build,
    build_command,
    version_text,
    built_with,
    cmake_is_true,
    generator_warning,
    parallel_jobs,
    read_cmake_cache,
    nanoseconds,
    read_cxx_compiler,
    programs_run,
    stamp_for,
    target_artifacts,
    whole_seconds,
)
from mutant_strain.operator_sites import Preprocessing

FIXTURE = Path(__file__).parent / "fixtures" / "sample_project"

ENTRIES: list[dict[str, object]] = [
    {
        "directory": "/work/build",
        "command": "/usr/bin/g++ -I/work/include -MD -MT obj.o -MF obj.o.d --coverage -o obj.o -c /work/src/math.cpp",
        "file": "/work/src/math.cpp",
    },
    {
        "directory": "/work/build",
        "arguments": ["/usr/bin/g++", "-fsanitize=address", "-o", "t.o", "-c", "../tests/t.cpp"],
        "file": "../tests/t.cpp",
    },
]


class BuildClockTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.mark = root / "journal" / "built"
        self.source = root / "a.cpp"
        self.source.write_bytes(b"int f();\n")

    def stamp_like_the_build(self, clock: BuildClock, later_by: int = 0) -> int:
        """Gives the source the time of the last build's mark, or one `later_by` nanoseconds after it."""
        clock.build_finished()
        stamp = self.mark.stat().st_mtime_ns + later_by
        os.utime(self.source, ns=(stamp, stamp))
        return stamp

    def test_before_the_first_build_a_source_is_left_as_it_was_written(self) -> None:
        written = self.source.stat().st_mtime_ns
        with mock.patch("mutant_strain.build.time.sleep") as sleep:
            BuildClock(self.mark).make_newer_than_the_build(self.source)
        sleep.assert_not_called()
        self.assertEqual(self.source.stat().st_mtime_ns, written)
        self.assertFalse(self.mark.exists())

    def test_every_build_leaves_its_mark(self) -> None:
        clock = BuildClock(self.mark, nanoseconds)
        clock.build_finished()
        first = clock.built_at
        self.assertEqual(first, self.mark.stat().st_mtime_ns)
        clock.build_finished()
        self.assertEqual(clock.built_at, self.mark.stat().st_mtime_ns)
        assert first is not None and clock.built_at is not None
        self.assertGreaterEqual(clock.built_at, first)

    def test_a_source_with_the_time_of_the_build_is_stamped_again_until_its_time_is_later(self) -> None:
        clock = BuildClock(self.mark, nanoseconds)
        same = self.stamp_like_the_build(clock)
        with mock.patch("mutant_strain.build.time.sleep") as sleep:
            clock.make_newer_than_the_build(self.source)
        self.assertGreater(self.source.stat().st_mtime_ns, same)
        # It looks again after a moment, however long the file system takes to stamp a later time.
        self.assertEqual({call.args for call in sleep.call_args_list}, {(STAMP_POLL_SECONDS,)})

    def test_a_source_that_is_later_than_the_build_already_is_left_alone(self) -> None:
        clock = BuildClock(self.mark, nanoseconds)
        later = self.stamp_like_the_build(clock, later_by=1)
        with mock.patch("mutant_strain.build.time.sleep") as sleep:
            clock.make_newer_than_the_build(self.source)
        sleep.assert_not_called()
        self.assertEqual(self.source.stat().st_mtime_ns, later)

    def test_for_a_tool_that_compares_whole_seconds_a_source_gets_a_later_second_than_the_build(self) -> None:
        clock = BuildClock(self.mark)
        # A nanosecond after the build is later, and in the same second.
        self.stamp_like_the_build(clock, later_by=1)
        clock.make_newer_than_the_build(self.source)
        self.assertGreater(int(self.source.stat().st_mtime), int(self.mark.stat().st_mtime))

    def test_a_time_is_read_to_the_nanosecond_or_as_whole_seconds(self) -> None:
        os.utime(self.source, ns=(1_700_000_000_123_456_789, 1_700_000_000_987_654_321))
        self.assertEqual(nanoseconds(self.source), 1_700_000_000_987_654_321)
        self.assertEqual(whole_seconds(self.source), 1_700_000_000)


class CompilationDatabaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.database = CompilationDatabase.from_entries(ENTRIES)

    def test_lookup_by_absolute_path(self) -> None:
        command = self.database.command_for(Path("/work/tests/t.cpp"))
        assert command is not None
        self.assertEqual(command.arguments[1], "-fsanitize=address")

    def test_unknown_file(self) -> None:
        self.assertIsNone(self.database.command_for(Path("/work/include/math.hpp")))

    def test_syntax_only_arguments_drop_outputs_and_dependency_files(self) -> None:
        command = self.database.command_for(Path("/work/src/math.cpp"))
        assert command is not None
        self.assertEqual(
            command.syntax_only_arguments(),
            ["/usr/bin/g++", "-I/work/include", "--coverage", "/work/src/math.cpp", "-fsyntax-only"],
        )

    def test_commands_are_listed(self) -> None:
        self.assertEqual(
            [command.file for command in self.database.commands],
            [Path("/work/src/math.cpp"), Path("/work/tests/t.cpp")],
        )

    def test_compile_command_is_a_value(self) -> None:
        command = CompileCommand(directory=Path("/b"), file=Path("/b/a.cpp"), arguments=("g++", "-c", "a.cpp"))
        self.assertEqual(command.syntax_only_arguments(), ["g++", "a.cpp", "-fsyntax-only"])


class SymlinkedCompilationDatabaseTest(unittest.TestCase):
    """Like macOS, where the temporary directory /var/folders is a symlink into /private/var."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.real_dir = Path(self._tmp.name).resolve() / "private"
        (self.real_dir / "src").mkdir(parents=True)
        (self.real_dir / "src" / "a.cpp").write_text("int f() { return 1; }\n")
        self.link_dir = Path(self._tmp.name).resolve() / "linked"
        self.link_dir.symlink_to(self.real_dir, target_is_directory=True)
        self.database = CompilationDatabase.from_entries(
            [
                {
                    "directory": str(self.link_dir / "build"),
                    "arguments": ["g++", "-c", "../src/a.cpp"],
                    "file": "../src/a.cpp",
                }
            ]
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_files_are_listed_by_their_resolved_path(self) -> None:
        self.assertEqual([command.file for command in self.database.commands], [self.real_dir / "src" / "a.cpp"])

    def test_lookup_by_either_path(self) -> None:
        self.assertIsNotNone(self.database.command_for(self.real_dir / "src" / "a.cpp"))
        self.assertIsNotNone(self.database.command_for(self.link_dir / "src" / "a.cpp"))


def compile_command(*arguments: str) -> CompileCommand:
    return CompileCommand(directory=Path("/b"), file=Path("/b/a.cpp"), arguments=("g++", *arguments, "-c", "a.cpp"))


class LanguageTest(unittest.TestCase):
    @staticmethod
    def is_c(file: str, *arguments: str) -> bool:
        return CompileCommand(Path("/b"), Path("/s") / file, (*arguments, "-c", file)).is_c()

    def test_a_c_file_that_a_c_compiler_driver_compiles_is_c(self) -> None:
        for driver in (("cc",), ("/usr/bin/gcc-15",), ("x86_64-linux-gnu-gcc",), ("ccache", "clang")):
            with self.subTest(driver=driver):
                self.assertTrue(self.is_c("a.c", *driver, "--coverage"))

    def test_a_cxx_compiler_driver_compiles_a_c_file_as_cxx(self) -> None:
        for driver in (("c++",), ("/usr/bin/g++-15",), ("ccache", "clang++-21")):
            with self.subTest(driver=driver):
                self.assertFalse(self.is_c("a.c", *driver, "--coverage"))

    def test_a_cxx_file_is_cxx_whatever_compiles_it(self) -> None:
        for file in ("a.cpp", "a.cc", "a.cxx", "a.C"):
            with self.subTest(file=file):
                self.assertFalse(self.is_c(file, "gcc", "--coverage"))

    def test_the_last_language_option_decides_before_anything_else(self) -> None:
        self.assertTrue(self.is_c("a.cpp", "g++", "-x", "c"))
        self.assertTrue(self.is_c("a.cpp", "g++", "-xc"))
        self.assertFalse(self.is_c("a.c", "gcc", "-x", "c++"))
        self.assertFalse(self.is_c("a.c", "gcc", "-xc", "-xc++"))
        self.assertTrue(self.is_c("a.c", "gcc", "-x", "c++", "-x", "none"))

    def test_a_language_option_that_names_no_language_chooses_none(self) -> None:
        # A `-x` that ends the command leaves it to the name of the file, as a command without one does.
        self.assertTrue(CompileCommand(Path("/b"), Path("/s/a.c"), ("gcc", "-c", "a.c", "-x")).is_c())


class PreprocessingTest(unittest.TestCase):
    """What a compile command gives the preprocessor, for an engine that reads a source as the build does."""

    def preprocessing(
        self, *arguments: str, header: str | None = None, defined: str = "", exit_code: int = 0
    ) -> Preprocessing | None:
        """The preprocessing of `/s/src/a.cpp`, or of `header` that it includes, when the compiler that
        `arguments` run prints `defined` for `-dM`."""
        command = CompileCommand(Path("/b"), Path("/s/src/a.cpp"), (*arguments, "-c", "../s/src/a.cpp"))

        def stand_in(run: list[str], **options: object) -> subprocess.CompletedProcess[str]:
            self.compiler, self.options = run, options
            return subprocess.CompletedProcess(run, exit_code, defined, "")

        with mock.patch("mutant_strain.build.subprocess.run", side_effect=stand_in):
            return command.preprocessing(command.file if header is None else Path(header))

    def test_headers_are_looked_for_beside_the_file_first_then_where_the_build_looks(self) -> None:
        options = ("-I/s/include", "-I", "gen", "-isystem", "/opt/x", "-iquote../q", "-idirafter", "late", "-O2")
        preprocessing = self.preprocessing("g++", *options)
        assert preprocessing is not None
        expected = ["/s/src", "/s/include", "/b/gen", "/opt/x", "/q", "/b/late"]
        self.assertEqual(preprocessing.include_dirs, tuple(map(Path, expected)))

    def test_a_header_is_looked_for_beside_the_header_first(self) -> None:
        preprocessing = self.preprocessing("g++", "-I/s/include", header="/s/include/lib/a.hpp")
        assert preprocessing is not None
        self.assertEqual(preprocessing.include_dirs, (Path("/s/include/lib"), Path("/s/include")))

    def test_the_macros_are_those_the_compiler_defines_with_the_options_of_the_build(self) -> None:
        defined = "#define __GNUC__ 15\n#define EMPTY \n#define SPACED a b\n#define TWICE(x) ((x) * 2)\n"
        options = ("-DX=1", "-UY", "--coverage", "-MD", "-MF", "a.d", "-include", "pch.hpp", "-o", "a.o")
        preprocessing = self.preprocessing("g++", *options, defined=defined)
        assert preprocessing is not None
        self.assertEqual(preprocessing.definitions, ("-D__GNUC__=15", "-DEMPTY=", "-DSPACED=a b"))
        self.assertFalse(preprocessing.is_c)
        self.assertEqual(self.compiler, ["g++", "-DX=1", "-UY", "--coverage", "-x", "c++", "-dM", "-E", "-"])
        self.assertEqual(
            self.options,
            {"cwd": Path("/b"), "input": "", "capture_output": True, "text": True, "errors": "replace", "check": False},
        )

    def test_the_language_of_the_unit_is_the_language_of_its_macros(self) -> None:
        for language in (("-x", "c"), ("-xc",)):
            with self.subTest(language=language):
                preprocessing = self.preprocessing("g++", *language, "-std=c11")
                assert preprocessing is not None
                self.assertTrue(preprocessing.is_c)
                self.assertEqual(self.compiler, ["g++", "-std=c11", "-x", "c", "-dM", "-E", "-"])

    def test_an_option_after_the_source_is_an_option_of_the_build(self) -> None:
        command = CompileCommand(Path("/b"), Path("/s/src/a.cpp"), ("g++", "-c", "../s/src/a.cpp", "-DLATE=1"))
        with mock.patch(
            "mutant_strain.build.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")
        ) as run:
            command.preprocessing(command.file)
        self.assertEqual(run.call_args.args[0], ["g++", "-DLATE=1", "-x", "c++", "-dM", "-E", "-"])

    def test_a_compiler_that_cannot_say_which_macros_it_defines_gives_nothing(self) -> None:
        self.assertIsNone(self.preprocessing("g++", "-fno-such-option", exit_code=1))
        with mock.patch("mutant_strain.build.subprocess.run", side_effect=OSError("no such file")):
            self.assertIsNone(compile_command().preprocessing(Path("/b/a.cpp")))


@unittest.skipUnless(shutil.which("g++") and shutil.which("gcc"), "needs gcc and g++")
class CompilerMacrosTest(unittest.TestCase):
    def definitions(self, *arguments: str) -> tuple[str, ...]:
        with tempfile.TemporaryDirectory() as directory:
            # Resolved, as the database of the build has each source: macOS reaches the folder through a symlink.
            folder = Path(directory).resolve()
            file = folder / arguments[-1]
            preprocessing = CompileCommand(folder, file, arguments).preprocessing(file)
        assert preprocessing is not None
        return preprocessing.definitions

    def test_the_definitions_of_the_build_are_among_the_macros(self) -> None:
        definitions = self.definitions("g++", "-DLEVEL=2", "-D__OPTIMIZE__", "-U__OPTIMIZE__", "-c", "a.cpp")
        self.assertIn("-DLEVEL=2", definitions)
        self.assertFalse(any(definition.startswith("-D__OPTIMIZE__=") for definition in definitions))

    def test_a_c_unit_has_the_macros_of_c(self) -> None:
        self.assertTrue(
            any(definition.startswith("-D__cplusplus=") for definition in self.definitions("g++", "-c", "a.cpp"))
        )
        self.assertFalse(
            any(definition.startswith("-D__cplusplus=") for definition in self.definitions("gcc", "-c", "a.c"))
        )


class CoverageFlagsTest(unittest.TestCase):
    def test_gcov_instrumentation(self) -> None:
        self.assertTrue(compile_command("--coverage").has_gcov_instrumentation())
        self.assertTrue(compile_command("-fprofile-arcs", "-ftest-coverage").has_gcov_instrumentation())
        self.assertFalse(compile_command("-fprofile-arcs").has_gcov_instrumentation())
        self.assertFalse(compile_command().has_gcov_instrumentation())

    def test_source_based_coverage(self) -> None:
        self.assertTrue(compile_command("-fprofile-instr-generate", "-fcoverage-mapping").has_source_based_coverage())
        self.assertFalse(compile_command("--coverage").has_source_based_coverage())


class VersionTextTest(unittest.TestCase):
    def test_it_is_what_the_program_prints_when_asked_for_its_version(self) -> None:
        said = subprocess.CompletedProcess([], 0, stdout="cmake version 3.28.3\n")
        with mock.patch("mutant_strain.build.subprocess.run", return_value=said) as run:
            self.assertEqual(version_text("cmake"), "cmake version 3.28.3\n")
        run.assert_called_once_with(["cmake", "--version"], capture_output=True, text=True, check=True)

    def test_a_program_that_is_not_there_or_that_fails_names_none(self) -> None:
        for problem in (FileNotFoundError("cmake"), subprocess.CalledProcessError(1, ["cmake", "--version"])):
            with self.subTest(problem=problem), mock.patch("mutant_strain.build.subprocess.run", side_effect=problem):
                self.assertIsNone(version_text("cmake"))


class TimesOfTheBuildToolTest(unittest.TestCase):
    """How finely the build tool of a build folder compares the times of files."""

    NINJA = {"CMAKE_GENERATOR": "Ninja", "CMAKE_MAKE_PROGRAM": "/opt/bin/ninja"}

    @staticmethod
    def stamp(cache: Mapping[str, str], version_output: str = "") -> tuple[object, mock.Mock]:
        said = subprocess.CompletedProcess([], 0, stdout=version_output)
        with mock.patch("mutant_strain.build.subprocess.run", return_value=said) as run:
            return stamp_for(cache), run

    def test_ninja_compares_to_the_nanosecond_since_1_9(self) -> None:
        for output in ("1.9.0\n", "1.13.2\n", "1.11.1.git.kitware.jobserver-1\n", "2.0.0\n"):
            with self.subTest(output=output):
                stamp, run = self.stamp(self.NINJA, output)
                self.assertIs(stamp, nanoseconds)
                run.assert_called_once_with(["/opt/bin/ninja", "--version"], capture_output=True, text=True, check=True)

    def test_an_older_ninja_and_one_that_names_no_version_are_taken_to_compare_whole_seconds(self) -> None:
        for output in ("1.8.2\n", "0.13.0\n", "", "ninja: error: unknown option\n"):
            with self.subTest(output=output):
                self.assertIs(self.stamp(self.NINJA, output)[0], whole_seconds)

    def test_ninja_of_a_multi_config_build_is_asked_as_well(self) -> None:
        cache = {**self.NINJA, "CMAKE_GENERATOR": "Ninja Multi-Config"}
        self.assertIs(self.stamp(cache, "1.12.1\n")[0], nanoseconds)

    def test_a_ninja_that_cannot_be_run_or_that_fails_is_taken_to_compare_whole_seconds(self) -> None:
        for problem in (FileNotFoundError("/opt/bin/ninja"), subprocess.CalledProcessError(1, ["/opt/bin/ninja"])):
            with self.subTest(problem=problem), mock.patch("mutant_strain.build.subprocess.run", side_effect=problem):
                self.assertIs(stamp_for(self.NINJA), whole_seconds)

    def test_any_other_tool_is_taken_to_compare_whole_seconds_without_being_asked(self) -> None:
        caches: tuple[dict[str, str], ...] = (
            {"CMAKE_GENERATOR": "Unix Makefiles", "CMAKE_MAKE_PROGRAM": "/usr/bin/make"},
            # A build folder that does not say where its Ninja is.
            {"CMAKE_GENERATOR": "Ninja"},
            {},
        )
        for cache in caches:
            with self.subTest(cache=cache):
                stamp, run = self.stamp(cache, "1.13.2\n")
                self.assertIs(stamp, whole_seconds)
                run.assert_not_called()


class GeneratorTest(unittest.TestCase):
    def test_ninja_builds_need_no_warning(self) -> None:
        self.assertIsNone(generator_warning({"CMAKE_GENERATOR": "Ninja"}))
        self.assertIsNone(generator_warning({"CMAKE_GENERATOR": "Ninja Multi-Config"}))

    def test_other_generators_are_warned_about_with_the_fix(self) -> None:
        self.assertEqual(
            generator_warning({"CMAKE_GENERATOR": "Unix Makefiles"}),
            "the build folder uses the Unix Makefiles generator; each mutant rebuilds faster with Ninja "
            "(reconfigure a fresh build folder with -G Ninja)",
        )

    def test_a_build_folder_that_names_no_generator_is_warned_about_as_one_of_an_unknown_generator(self) -> None:
        warning = generator_warning({})
        assert warning is not None
        self.assertTrue(warning.startswith("the build folder uses the unknown generator; "), warning)

    def test_makefile_builds_run_one_job_per_cpu(self) -> None:
        self.assertEqual(parallel_jobs({"CMAKE_GENERATOR": "Unix Makefiles"}, {}, 8), 8)
        self.assertEqual(parallel_jobs({"CMAKE_GENERATOR": "MinGW Makefiles"}, {}, 4), 4)

    def test_generators_that_parallelize_on_their_own_are_left_alone(self) -> None:
        self.assertIsNone(parallel_jobs({"CMAKE_GENERATOR": "Ninja"}, {}, 8))
        self.assertIsNone(parallel_jobs({"CMAKE_GENERATOR": "NMake Makefiles"}, {}, 8))
        self.assertIsNone(parallel_jobs({}, {}, 8))

    def test_an_explicit_parallel_level_wins(self) -> None:
        cache = {"CMAKE_GENERATOR": "Unix Makefiles"}
        self.assertIsNone(parallel_jobs(cache, {"CMAKE_BUILD_PARALLEL_LEVEL": "2"}, 8))
        self.assertIsNone(parallel_jobs(cache, {"MAKEFLAGS": "-j3"}, 8))
        self.assertIsNone(parallel_jobs(cache, {"MAKEFLAGS": "--jobs=3"}, 8))
        self.assertEqual(parallel_jobs(cache, {"MAKEFLAGS": "-k"}, 8), 8)

    def test_build_command_passes_the_job_count(self) -> None:
        self.assertEqual(
            build_command(Path("b"), ["t"], jobs=6), ["cmake", "--build", "b", "--target", "t", "--parallel", "6"]
        )
        self.assertEqual(build_command(Path("b")), ["cmake", "--build", "b"])

    def test_build_command_names_every_target_in_the_one_call(self) -> None:
        self.assertEqual(
            build_command(Path("b"), ["unit_tests", "helper", "driver"]),
            ["cmake", "--build", "b", "--target", "unit_tests", "helper", "driver"],
        )

    def test_build_command_without_a_target_builds_everything_with_the_jobs(self) -> None:
        self.assertEqual(build_command(Path("b"), [], jobs=2), ["cmake", "--build", "b", "--parallel", "2"])


class BuildFolderTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.build_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cache_entries_are_keyed_by_name(self) -> None:
        (self.build_dir / "CMakeCache.txt").write_text(
            "# comment\n// help text\n\nCMAKE_UNITY_BUILD:BOOL=ON\nCMAKE_HOME_DIRECTORY:INTERNAL=/src/a=b\n"
        )
        self.assertEqual(
            read_cmake_cache(self.build_dir), {"CMAKE_UNITY_BUILD": "ON", "CMAKE_HOME_DIRECTORY": "/src/a=b"}
        )

    def test_missing_cache_is_empty(self) -> None:
        self.assertEqual(read_cmake_cache(self.build_dir), {})

    def test_cmake_truth(self) -> None:
        for value in ("ON", "on", "1", "YES", "TRUE", "Y", "2"):
            with self.subTest(value=value):
                self.assertTrue(cmake_is_true(value))
        for value in ("", "OFF", "0", "NO", "FALSE", "NOTFOUND", "IGNORE"):
            with self.subTest(value=value):
                self.assertFalse(cmake_is_true(value))

    def test_compiler_is_read_from_cmake_files(self) -> None:
        compiler_dir = self.build_dir / "CMakeFiles" / "3.28.1"
        compiler_dir.mkdir(parents=True)
        (compiler_dir / "CMakeCXXCompiler.cmake").write_text(
            'set(CMAKE_CXX_COMPILER "/usr/bin/c++")\nset(CMAKE_CXX_COMPILER_ID "GNU")\n'
            'set(CMAKE_CXX_COMPILER_VERSION "13.2.0")\n'
        )
        self.assertEqual(read_cxx_compiler(self.build_dir), CompilerIdentity("GNU", "13.2.0"))

    def test_unknown_compiler_is_none(self) -> None:
        self.assertIsNone(read_cxx_compiler(self.build_dir))


def target(name: str, *dependencies: str, linked: bool = True) -> Target:
    return Target(name, frozenset(), Path("/build/CMakeFiles") / f"{name}.dir", frozenset(dependencies), linked)


class ProgramsRunTest(unittest.TestCase):
    """Which programs a test ran, from the coverage data files that their object files wrote."""

    TARGETS = {
        each.name: each
        for each in (
            target("driver"),
            target("helper", "core"),
            target("core", linked=False),
            target("unit_tests", "plugin_api"),
            target("plugin_api", "core"),
        )
    }

    def run_by(self, own: str | None, *data_files: str) -> list[str]:
        files = [Path("/build/CMakeFiles") / data_file for data_file in data_files]
        return programs_run(self.TARGETS, files, None if own is None else self.TARGETS[own])

    def test_a_program_the_test_started_is_named(self) -> None:
        self.assertEqual(
            self.run_by("driver", "driver.dir/driver.cpp.gcda", "helper.dir/src/main.cpp.gcda"), ["helper"]
        )

    def test_an_archive_is_not_named_because_nothing_runs_it_on_its_own(self) -> None:
        self.assertEqual(self.run_by("driver", "core.dir/core.cpp.gcda"), [])

    def test_what_the_tests_own_target_is_built_from_is_not_named_again(self) -> None:
        self.assertEqual(self.run_by("unit_tests", "unit_tests.dir/a.cpp.gcda", "plugin_api.dir/api.cpp.gcda"), [])

    def test_a_program_that_wrote_no_data_did_not_run(self) -> None:
        self.assertEqual(self.run_by("driver", "driver.dir/driver.cpp.gcda"), [])

    def test_what_each_test_ran_is_remembered_without_its_own_program(self) -> None:
        programs = OtherPrograms(self.TARGETS)
        data_files = [Path("/build/CMakeFiles") / name for name in ("driver.dir/a.gcda", "helper.dir/b.gcda")]

        programs.remember("drives_helper", self.TARGETS["driver"], data_files)
        programs.remember("unit", self.TARGETS["unit_tests"], [Path("/build/CMakeFiles/unit_tests.dir/a.gcda")])

        self.assertEqual(programs.by_test, {"drives_helper": ["helper"], "unit": []})

    def test_a_test_without_a_target_names_every_program_it_ran(self) -> None:
        self.assertEqual(
            self.run_by(None, "driver.dir/driver.cpp.gcda", "helper.dir/main.cpp.gcda"), ["driver", "helper"]
        )

    def test_a_target_is_built_with_everything_it_depends_on_however_indirectly(self) -> None:
        self.assertEqual(built_with(self.TARGETS["unit_tests"], self.TARGETS), {"unit_tests", "plugin_api", "core"})

    def test_a_dependency_without_a_file_of_its_own_is_still_named(self) -> None:
        self.assertEqual(built_with(target("tool", "headers"), self.TARGETS), {"tool", "headers"})


@unittest.skipUnless(shutil.which("cmake") and shutil.which("g++"), "needs cmake and g++")
class TargetBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.build_dir = Path(self._tmp.name).resolve()
        subprocess.run(["cmake", "-S", str(FIXTURE), "-B", str(self.build_dir)], check=True, capture_output=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_artifacts_map_to_their_targets(self) -> None:
        artifacts = target_artifacts(self.build_dir)
        self.assertEqual(artifacts[self.build_dir / "sample_tests"].name, "sample_tests")
        self.assertEqual(artifacts[self.build_dir / "other_tests"].name, "other_tests")

    def test_targets_list_their_own_sources(self) -> None:
        artifacts = target_artifacts(self.build_dir)
        self.assertEqual(
            artifacts[self.build_dir / "sample_tests"].sources, {(FIXTURE / "tests" / "sample_tests.cpp").resolve()}
        )

    def test_targets_say_what_they_are_and_what_they_depend_on(self) -> None:
        artifacts = target_artifacts(self.build_dir)
        program, library = artifacts[self.build_dir / "sample_tests"], artifacts[self.build_dir / "libsample.a"]
        self.assertTrue(program.is_linked)
        self.assertEqual(program.dependencies, {"sample"})
        self.assertFalse(library.is_linked)
        self.assertEqual(library.dependencies, set())

    def test_targets_know_where_their_object_files_go(self) -> None:
        self.assertTrue(build(self.build_dir, ["sample_tests"]))
        artifacts = target_artifacts(self.build_dir)
        compiled = artifacts[self.build_dir / "libsample.a"].objects / "src" / "sample.cpp.o"
        self.assertTrue(compiled.is_file(), compiled)

    def test_a_target_of_a_subdirectory_has_its_object_files_under_that_folder_of_the_build(self) -> None:
        source_dir, build_dir = self.build_dir / "nested", self.build_dir / "nested-build"
        (source_dir / "tools").mkdir(parents=True)
        (source_dir / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.16)\nproject(nested CXX)\nadd_subdirectory(tools)\n"
        )
        (source_dir / "tools" / "CMakeLists.txt").write_text("add_executable(helper helper.cpp)\n")
        (source_dir / "tools" / "helper.cpp").write_text("int main() {}\n")
        subprocess.run(["cmake", "-S", str(source_dir), "-B", str(build_dir)], check=True, capture_output=True)
        self.assertTrue(build(build_dir, ["helper"]))

        helper = target_artifacts(build_dir)[build_dir / "tools" / "helper"]

        self.assertTrue((helper.objects / "helper.cpp.o").is_file(), helper.objects)

    def test_building_a_target_leaves_other_targets_alone(self) -> None:
        self.assertTrue(build(self.build_dir, ["sample_tests"]))
        self.assertTrue((self.build_dir / "sample_tests").is_file())
        self.assertFalse((self.build_dir / "other_tests").exists())

    def test_one_build_makes_every_target_it_is_given(self) -> None:
        self.assertTrue(build(self.build_dir, ["sample_tests", "other_tests"]))
        self.assertTrue((self.build_dir / "sample_tests").is_file())
        self.assertTrue((self.build_dir / "other_tests").is_file())


@unittest.skipUnless(shutil.which("cmake"), "needs cmake")
class BuildStepsTest(unittest.TestCase):
    """What `build` gives the steps of a build and passes on of what they print."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.source = Path(self._tmp.name) / "source"
        self.source.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def lines_of_a_build(self, *steps: str, environ: Mapping[str, str] | None = None) -> list[str]:
        """What a build prints whose steps are these arguments of `cmake -E`."""
        commands = " ".join(f"COMMAND ${{CMAKE_COMMAND}} -E {step}" for step in steps)
        (self.source / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.18)\nproject(steps NONE)\n"
            f"add_custom_target(step ALL {commands} VERBATIM)\n",
            encoding="utf-8",
        )
        build_dir = self.source.parent / "build"
        subprocess.run(["cmake", "-S", str(self.source), "-B", str(build_dir)], check=True, capture_output=True)
        lines: list[str] = []
        self.assertTrue(build(build_dir, [], lines.append, None, environ))
        return lines

    def test_the_steps_of_a_build_get_the_variables_it_is_given_on_top_of_the_environment(self) -> None:
        lines = self.lines_of_a_build("environment", environ={"SAID_TO_THE_BUILD": "set for the build"})
        self.assertIn("SAID_TO_THE_BUILD=set for the build", lines)
        self.assertTrue(any(line.startswith("PATH=") for line in lines), lines)

    def test_the_steps_of_a_build_do_not_see_the_debug_servers_of_the_shell(self) -> None:
        # A step may run tests, and a sanitizer's symbolizer asks those servers before it finishes a report.
        for environ in (None, {"SAID_TO_THE_BUILD": "set for the build"}):
            with self.subTest(environ=environ), mock.patch.dict(os.environ, {"DEBUGINFOD_URLS": "https://x.example"}):
                lines = self.lines_of_a_build("environment", environ=environ)
                self.assertFalse([line for line in lines if line.startswith("DEBUGINFOD_URLS=")])
                self.assertTrue(any(line.startswith("PATH=") for line in lines), lines)

    def test_a_line_a_step_prints_arrives_whole_but_for_the_end_of_the_line(self) -> None:
        lines = self.lines_of_a_build('echo "ends in two spaces  "', 'echo "ends in an X"')
        self.assertIn("ends in two spaces  ", lines)
        self.assertIn("ends in an X", lines)

    def test_what_a_step_prints_that_is_not_utf8_arrives_with_those_bytes_replaced(self) -> None:
        (self.source / "latin1.txt").write_bytes(b"caf\xe9 au lait\n")
        self.assertIn("caf\ufffd au lait", self.lines_of_a_build("cat ${CMAKE_CURRENT_SOURCE_DIR}/latin1.txt"))


class BuildProcessTest(unittest.TestCase):
    def test_a_build_runs_the_command_for_its_target_and_its_number_of_jobs(self) -> None:
        with mock.patch("mutant_strain.build.subprocess.Popen") as popen:
            popen.return_value.__enter__.return_value.stdout = []
            build(Path("/build"), ["sample_tests", "other_tests"], jobs=3)
        [command] = popen.call_args.args
        self.assertEqual(
            command, ["cmake", "--build", "/build", "--target", "sample_tests", "other_tests", "--parallel", "3"]
        )


if __name__ == "__main__":
    unittest.main()
