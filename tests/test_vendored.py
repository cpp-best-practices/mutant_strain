import unittest

from mutant_strain.vendored import bundled_folder, count_by_bundled_folder, warning


class BundledFolderTest(unittest.TestCase):
    def test_a_folder_named_for_third_party_code(self) -> None:
        for path, folder in (
            ("third_party/fmt/format.h", "third_party"),
            ("src/contrib/dragonbox.h", "src/contrib"),
            ("extern/zlib/inflate.c", "extern"),
            ("external/json.hpp", "external"),
            ("lib/vendor/sqlite3.c", "lib/vendor"),
            ("ThirdParty/stb/stb_image.h", "ThirdParty"),
            ("build/_deps/catch2-src/src/catch.cpp", "build/_deps"),
            ("include/spdlog/fmt/bundled/format.h", "include/spdlog/fmt/bundled"),
        ):
            with self.subTest(path=path):
                self.assertEqual(bundled_folder(path), folder)

    def test_a_folder_named_after_a_test_framework_whatever_its_version(self) -> None:
        for path, folder in (
            ("test/googletest-1.16.0/googletest/src/gtest.cc", "test/googletest-1.16.0"),
            ("tests/gtest/gtest-all.cc", "tests/gtest"),
            ("test/gmock/gmock.h", "test/gmock"),
            ("tests/Catch2/catch.hpp", "tests/Catch2"),
            ("tests/catch2-v3.5.2/src/catch_amalgamated.cpp", "tests/catch2-v3.5.2"),
            ("tests/doctest/doctest.h", "tests/doctest"),
        ):
            with self.subTest(path=path):
                self.assertEqual(bundled_folder(path), folder)

    def test_the_outermost_such_folder_is_the_one_to_exclude(self) -> None:
        self.assertEqual(bundled_folder("third_party/googletest/src/gtest.cc"), "third_party")

    def test_a_name_that_only_contains_such_a_word_is_the_projects_own(self) -> None:
        for path in (
            "src/parser.cpp",
            "src/external_api/client.cpp",
            "src/vendors/list.cpp",
            "src/gtest_helpers/printers.cpp",
            "src/contributors.cpp",
            "src/doctest.cpp",
            "vendor.cpp",
        ):
            with self.subTest(path=path):
                self.assertIsNone(bundled_folder(path))


class CountTest(unittest.TestCase):
    def test_each_folder_is_counted_in_the_order_it_first_appears(self) -> None:
        files = ["src/a.cpp", "third_party/b.h", "test/gtest/gtest.cc", "third_party/c/d.h", "src/a.cpp"]

        self.assertEqual(list(count_by_bundled_folder(files).items()), [("third_party", 2), ("test/gtest", 1)])

    def test_a_project_without_bundled_code_has_none(self) -> None:
        self.assertEqual(count_by_bundled_folder(["src/a.cpp", "include/a.hpp"]), {})


class WarningTest(unittest.TestCase):
    def test_it_gives_the_share_and_the_line_that_ends_it(self) -> None:
        text = warning("test/googletest-1.16.0", 413, 1663)

        self.assertIn(
            "413 of 1663 mutants are in test/googletest-1.16.0, which looks like bundled third-party code", text
        )
        self.assertIn('add "test/googletest-1.16.0/**" to exclude in mutant_strain.toml', text)
        self.assertIn("not_vendored", text)

    def test_it_ends_with_what_to_do_when_the_folder_is_the_projects_own_code(self) -> None:
        self.assertTrue(
            warning("vendor", 1, 4).endswith(
                'add "vendor/**" to exclude in mutant_strain.toml; if it is this project\'s own code, name it under '
                "not_vendored instead"
            )
        )

    def test_one_mutant_is_one_mutant(self) -> None:
        self.assertIn("1 of 4 mutants is in vendor,", warning("vendor", 1, 4))
        self.assertIn("1 of 1 mutant is in vendor,", warning("vendor", 1, 1))


if __name__ == "__main__":
    unittest.main()
