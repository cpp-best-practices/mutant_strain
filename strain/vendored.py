"""Folders that, by their names, hold the code of others that a project bundles, not its own."""

import re
from collections.abc import Iterable

from .config import CONFIG_FILE
from .console import plural

# Where projects keep code they did not write.
BUNDLED_FOLDERS = frozenset(
    {"third_party", "thirdparty", "3rdparty", "vendor", "vendored", "bundled", "extern", "external", "contrib", "_deps"}
)
# A copy of a test framework, with or without its version: `googletest-1.16.0`, `catch2-v3.5.2`, `doctest`.
TEST_FRAMEWORK = re.compile(r"(?:googletest|googlemock|gtest|gmock|catch2|doctest)(?:-release)?(?:[-_]v?\d[\d.]*)?")


def bundled_folder(relative_path: str) -> str | None:
    """The outermost folder of `relative_path` whose name says it holds third-party code; None when none does."""
    folders = relative_path.split("/")[:-1]
    for depth, folder in enumerate(folders, start=1):
        name = folder.lower()
        if name in BUNDLED_FOLDERS or TEST_FRAMEWORK.fullmatch(name):
            return "/".join(folders[:depth])
    return None


def count_by_bundled_folder(files: Iterable[str]) -> dict[str, int]:
    """How many of `files`, with repeats, are in each bundled folder, in the order the folders first appear."""
    counts: dict[str, int] = {}
    for file in files:
        folder = bundled_folder(file)
        if folder is not None:
            counts[folder] = counts.get(folder, 0) + 1
    return counts


def warning(folder: str, count: int, total: int) -> str:
    """What to tell someone whose run is about to mutate `count` of its `total` mutants in `folder`."""
    return (
        f"{count} of {plural(total, 'mutant')} {'is' if count == 1 else 'are'} in {folder}, which looks like bundled "
        "third-party code: a survivor there says "
        f'nothing about the tests of this project. To skip it, add "{folder}/**" to exclude in {CONFIG_FILE}; if it '
        "is this project's own code, name it under not_vendored instead"
    )
