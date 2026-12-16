import importlib.util
import re
import tomllib
import unittest
from typing import Any
from pathlib import Path

from mutant_strain import cppcheck_engine

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "ci.yml"
ACTION_REFERENCE = re.compile(r"^\s*(?:-\s*)?uses:\s*(?P<reference>\S+)", re.MULTILINE)
FULL_COMMIT = re.compile(r"@[0-9a-f]{40}")
README = ROOT / "README.md"
MUTMUT = importlib.util.find_spec("mutmut")
LOCK_FILE = re.compile(r"-r (requirements-[\w-]+\.txt)")
# The first byte of an input for the fuzz target: an odd one has atheris read the rest as ASCII, this even one as UTF-16.
ASCII_SEED, UTF16_SEED = b"A", b"\x02"
PINNED_WITH_A_HASH = re.compile(r"(?m)^([\w.-]+)==[\w.]+ \\\n +--hash=sha256:[0-9a-f]{64}")


def workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def pyproject() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def job(name: str) -> str:
    """The workflow's text of the job with the id `name`."""
    match = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  \S|\Z)", workflow_text())
    assert match is not None, f"the workflow has no {name} job"
    return match[1]


def supported_cppcheck_versions() -> list[str]:
    """The versions of cppcheck in the README's table of those that the engine supports, oldest first."""
    section = README.read_text(encoding="utf-8").partition("\n### cppcheck versions\n")[2].partition("\n#")[0]
    return re.findall(r"(?m)^\| (\d+\.\d+\.\d+) \|", section)


def pinned_packages(locks: list[str]) -> set[str]:
    """The packages that the lock files named `locks` pin to one version with a hash."""
    return {name for lock in locks for name in PINNED_WITH_A_HASH.findall((ROOT / lock).read_text(encoding="utf-8"))}


def unexplained_suppressions(path: Path) -> list[str]:
    """The `type: ignore` comments in `path` that no comment on the line above explains."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [
        f"{path.name}:{number}"
        for number, line in enumerate(lines[1:], start=2)
        if "# type: ignore[" in line and not lines[number - 2].lstrip().startswith("#")
    ]


def requirements(path: Path) -> list[str]:
    """The lines of a requirements `.in` file that name a requirement."""
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


class ProjectValidatorJobTest(unittest.TestCase):
    def test_ci_checks_out_the_validator_main_branch(self) -> None:
        text = workflow_text()
        self.assertIn("repository: cpp-best-practices/project_validator", text)
        self.assertRegex(text, r"\bref: main\b")

    def test_ci_runs_the_validator_on_this_project(self) -> None:
        self.assertRegex(workflow_text(), r"python3? -m project_validator\b[^\n]*--exclude tests/fixtures")


def readme_ci_job() -> str:
    section = README.read_text(encoding="utf-8").partition("\n## CI\n")[2].partition("\n## ")[0]
    match = re.search(r"```yaml\n(.*?)```", section, re.S)
    assert match is not None, "the README's CI section has no yaml job"
    return match.group(1)


def steps(job: str) -> list[str]:
    return re.split(r"\n(?=      - )", job.partition("    steps:\n")[2])


class ReadmeCiRecipeTest(unittest.TestCase):
    """The documented job must fail when mutant_strain does, even though its output goes through a pipe."""

    def test_the_step_that_runs_it_pipes_its_output_with_pipefail(self) -> None:
        [step] = [step for step in steps(readme_ci_job()) if "mutant_strain run" in step]
        self.assertIn("| tee", step)
        self.assertRegex(step, r"(?m)^        shell: bash\b")

    def test_the_reports_are_kept_when_the_run_fails(self) -> None:
        job = readme_ci_job()
        for marker in ("GITHUB_STEP_SUMMARY", "upload-artifact"):
            [step] = [step for step in steps(job) if marker in step]
            self.assertIn("if: always()", step, marker)

    def test_since_has_the_base_branch_to_compare_with(self) -> None:
        job = readme_ci_job()
        self.assertIn("--since", job)
        self.assertIn("fetch-depth: 0", job)


class ValidatorStandardsTest(unittest.TestCase):
    def test_ci_runs_the_tests_with_warnings_as_errors(self) -> None:
        self.assertRegex(workflow_text(), r"python -W error -m pytest")

    def test_ci_measures_branch_coverage(self) -> None:
        self.assertRegex(workflow_text(), r"coverage run --branch -m pytest")

    def test_ci_enforces_formatting(self) -> None:
        self.assertIn("ruff format --check", workflow_text())
        self.assertRegex((ROOT / "pyproject.toml").read_text(encoding="utf-8"), r"(?m)^\[tool\.ruff\]")

    def test_ci_covers_several_operating_systems_and_python_versions(self) -> None:
        matrix = re.search(r"os: \[(?P<os>[^\]]*)\]\s+python: \[(?P<python>[^\]]*)\]", workflow_text())
        self.assertIsNotNone(matrix)
        assert matrix is not None
        self.assertGreaterEqual(len(matrix["os"].split(",")), 2)
        self.assertGreaterEqual(len(matrix["python"].split(",")), 2)

    def test_dependencies_are_updated_automatically(self) -> None:
        self.assertTrue((ROOT / ".github" / "dependabot.yml").is_file())


class LockFilesTest(unittest.TestCase):
    """Dependabot recompiles a lock file with Python 3.11, the lowest version `requires-python` allows."""

    def test_the_fuzzing_job_installs_atheris_from_a_lock_file_with_hashes(self) -> None:
        self.assertIn("atheris", pinned_packages(LOCK_FILE.findall(job("fuzzing"))))

    def test_no_requirement_has_an_environment_marker(self) -> None:
        # pip-compile leaves out a requirement whose marker is false where it runs, so Dependabot would drop it.
        sources = sorted(ROOT.glob("requirements-*.in"))
        self.assertTrue(sources)
        self.assertEqual([line for source in sources for line in requirements(source) if ";" in line], [])

    def test_every_lock_file_is_audited(self) -> None:
        audited = re.search(r"(?m)^ +inputs: (.+)$", job("dependency-audit"))
        assert audited is not None
        self.assertEqual(sorted(audited[1].split()), sorted(lock.name for lock in ROOT.glob("requirements-*.txt")))


def seeds() -> list[Path]:
    """The inputs that the fuzzing job starts from."""
    corpus = ROOT / "fuzz" / "corpus"
    return sorted(path for path in corpus.iterdir() if path.is_file()) if corpus.is_dir() else []


def action_references() -> list[str]:
    return [
        match["reference"]
        for workflow in sorted(WORKFLOWS.glob("*.yml"))
        for match in ACTION_REFERENCE.finditer(workflow.read_text(encoding="utf-8"))
    ]


class ProjectValidatorFindingsTest(unittest.TestCase):
    """Each test answers one finding `project_validator --strict` reported in CI."""

    def test_every_action_is_pinned_to_a_full_commit(self) -> None:
        references = action_references()
        self.assertTrue(references)
        self.assertEqual([reference for reference in references if not FULL_COMMIT.search(reference)], [])

    def test_ci_lints_its_workflows(self) -> None:
        self.assertRegex(workflow_text(), r"\bzizmor\b[^\n]*\.github")

    def test_ci_audits_the_dependencies(self) -> None:
        self.assertIn("pypa/gh-action-pip-audit@", workflow_text())

    def test_ci_scans_for_secrets(self) -> None:
        self.assertIn("trufflesecurity/trufflehog@", workflow_text())

    def test_ci_type_checks_strictly(self) -> None:
        self.assertRegex(workflow_text(), r"python -m mypy\b")
        self.assertRegex((ROOT / "pyproject.toml").read_text(encoding="utf-8"), r"(?m)^\[tool\.mypy\]\nstrict = true$")

    def test_security_policy_says_how_to_report_a_vulnerability(self) -> None:
        policy = ROOT / "SECURITY.md"
        self.assertTrue(policy.is_file())
        self.assertIn("/security/advisories/new", policy.read_text(encoding="utf-8"))

    def test_readme_shows_ci_and_quality_badges(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("actions/workflows/ci.yml/badge.svg", readme)
        self.assertRegex(readme, r"api\.scorecard\.dev/projects/\S+/badge")

    def test_scorecard_results_are_published_for_the_badge(self) -> None:
        scorecard = WORKFLOWS / "scorecard.yml"
        self.assertTrue(scorecard.is_file())
        self.assertIn("publish_results: true", scorecard.read_text(encoding="utf-8"))

    def test_ci_checks_that_the_images_decode(self) -> None:
        self.assertRegex(workflow_text(), r"git ls-files -z '\*\.png' \| xargs -0 [^\n]*\bpngcheck\b")

    def test_ci_fails_when_coverage_falls(self) -> None:
        self.assertGreater(pyproject()["tool"]["coverage"].get("report", {}).get("fail_under", 0), 0)

    def test_ci_type_checks_every_folder_of_python_code(self) -> None:
        folders = {path.parent.name for path in ROOT.glob("[!.]*/*.py")}
        self.assertLessEqual(folders, set(pyproject()["tool"]["mypy"]["files"]))

    def test_coverage_is_measured_on_the_tools_too(self) -> None:
        self.assertLessEqual({"mutant_strain", "tools"}, set(pyproject()["tool"]["coverage"]["run"]["source"]))

    def test_every_type_check_suppression_says_why(self) -> None:
        sources = sorted(path for folder in ("mutant_strain", "fuzz", "tools") for path in (ROOT / folder).glob("*.py"))
        self.assertEqual([each for source in sources for each in unexplained_suppressions(source)], [])

    def test_ci_validates_the_files_that_have_a_published_schema(self) -> None:
        checks = job("schema-validation")
        self.assertIn("check-jsonschema --builtin-schema vendor.dependabot .github/dependabot.yml", checks)
        self.assertIn("validate-pyproject pyproject.toml", checks)

    def test_ci_runs_the_atheris_fuzz_target_from_the_seeds_the_repository_keeps(self) -> None:
        target = ROOT / "fuzz" / "fuzz_mutators.py"
        self.assertRegex(target.read_text(encoding="utf-8"), r"(?m)^\s*atheris\.Setup\(")
        # A run that starts from nothing spends its two minutes finding out what C++ looks like.
        self.assertRegex(workflow_text(), r"python fuzz/fuzz_mutators\.py fuzz/corpus -max_total_time=\d+")
        self.assertTrue(seeds())

    def test_the_fuzz_target_checks_the_tree_sitter_engine_which_the_fuzzing_job_installs(self) -> None:
        target = (ROOT / "fuzz" / "fuzz_mutators.py").read_text(encoding="utf-8")
        self.assertIn("Engine.TREE_SITTER", target)
        self.assertLessEqual({"tree-sitter", "tree-sitter-cpp"}, pinned_packages(LOCK_FILE.findall(job("fuzzing"))))

    def test_every_seed_starts_with_a_byte_that_says_how_the_fuzz_target_reads_the_rest(self) -> None:
        # atheris takes the first byte of an input for the encoding of the rest; a seed pasted as it is in a source
        # file is read as UTF-16 or UTF-32 whenever that byte happens to be even, which leaves no C++ of it.
        self.assertEqual([seed.name for seed in seeds() if seed.read_bytes()[:1] not in (ASCII_SEED, UTF16_SEED)], [])

    def test_ci_mutation_tests_the_changed_functions(self) -> None:
        self.assertIn("mutmut", pyproject()["tool"])
        mutation = job("mutation-testing")
        self.assertIn('python tools/changed_mutants.py "$BASE" > patterns.txt', mutation)
        self.assertIn('mutmut run "${patterns[@]}"', mutation)

    def test_the_mutation_run_stops_before_ci_cancels_its_job(self) -> None:
        mutation = job("mutation-testing")
        budget = re.search(r"budget=\$\(\((\d+) \* 60\)\)", mutation)
        grace = re.search(r'timeout --signal=INT --kill-after=(\d+)m "\$budget" mutmut run', mutation)
        limit = re.search(r"timeout-minutes: (\d+)", mutation)
        assert budget is not None and grace is not None and limit is not None
        self.assertLess(int(budget[1]) + int(grace[1]), int(limit[1]))

    def test_a_surviving_mutant_fails_the_mutation_job(self) -> None:
        # mutmut exits with success whatever survives, so the job judges the results itself, in a shell that fails
        # when any command of a pipeline does, and with nothing after the verdict that could hide it.
        step = job("mutation-testing").partition("- name: Fail on the surviving mutants")[2]
        self.assertIn("shell: bash", step)
        [verdict] = [line.strip() for line in step.splitlines() if "tools/mutation_verdict.py" in line]
        self.assertEqual(
            verdict.removeprefix("run: "),
            'mutmut results --all true | python tools/mutation_verdict.py patterns.txt | tee -a "$GITHUB_STEP_SUMMARY"',
        )

    @unittest.skipUnless(MUTMUT, "needs mutmut")
    def test_changed_functions_that_hold_nothing_to_mutate_do_not_fail_the_job(self) -> None:
        # mutmut exits 1 with these words when the patterns match no mutant, which says nothing against the tests.
        words = "Filtered for specific mutants, but nothing matches"
        self.assertIn(f"grep -q '{words}' mutmut.log", job("mutation-testing"))
        assert MUTMUT is not None and MUTMUT.origin is not None
        self.assertIn(words, Path(MUTMUT.origin).with_name("__main__.py").read_text(encoding="utf-8"))


class CppcheckVersionsTest(unittest.TestCase):
    """CI tests the oldest and the newest cppcheck that the engine supports (#143)."""

    def test_ci_builds_the_oldest_and_the_newest_version_that_the_readme_lists(self) -> None:
        listed = supported_cppcheck_versions()
        self.assertGreater(len(listed), 1)
        self.assertEqual(re.findall(r'(?m)^ +- cppcheck: "([\d.]+)"$', job("cppcheck")), [listed[0], listed[-1]])

    def test_the_oldest_version_listed_is_the_oldest_that_the_engine_takes(self) -> None:
        major, minor, _ = supported_cppcheck_versions()[0].split(".")
        self.assertEqual((int(major), int(minor)), cppcheck_engine.OLDEST_VERSION)

    def test_the_job_checks_what_it_built_and_that_the_engine_takes_it_before_the_tests(self) -> None:
        steps = job("cppcheck")
        checks = steps.index('test "$(cppcheck --version)" = "Cppcheck $VERSION"')
        takes = steps.index("sys.exit(unavailable())")
        self.assertLess(checks, takes)
        self.assertLess(takes, steps.index("python -W error -m pytest"))
        self.assertIn("sha256sum --check", steps)


if __name__ == "__main__":
    unittest.main()
