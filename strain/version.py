"""Which mutant_strain this is: its version, and the commit it came from when that is known.

The package is installed from git as often as from a release, and two such copies share a version number, so a bug
report or a log needs the commit as well.
"""

import json
import subprocess
from importlib import metadata
from pathlib import Path

from . import NAME

DISTRIBUTION = "mutant-strain"
# How pip names the record of where it installed a package from.
INSTALL_RECORD = "direct_url.json"
COMMIT_LENGTH = 7


def package_version() -> str:
    try:
        return metadata.version(DISTRIBUTION)
    except metadata.PackageNotFoundError:
        return "unknown"


def recorded_install() -> str | None:
    """What pip recorded about where it installed the package from; None when it recorded nothing."""
    try:
        return metadata.distribution(DISTRIBUTION).read_text(INSTALL_RECORD)
    except metadata.PackageNotFoundError:
        return None


def installed_commit(recorded: str | None) -> str | None:
    """The commit of an install from a git repository, from what pip `recorded` about it."""
    if recorded is None:
        return None
    try:
        source = json.loads(recorded)["vcs_info"]
        return str(source["commit_id"])[:COMMIT_LENGTH] if source["vcs"] == "git" else None
    except (ValueError, TypeError, KeyError):
        return None


def checkout_commit(package: Path) -> str | None:
    """The commit a checkout of the sources is at, when `package` is the package folder in the root of one."""
    root = package.parent
    if not (root / ".git").exists():
        return None
    try:
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", f"--short={COMMIT_LENGTH}", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return head.stdout.strip() or None


def describe() -> str:
    """`mutant_strain 0.1.0 (e18941d)`, or without the commit when the package came from a release."""
    commit = installed_commit(recorded_install()) or checkout_commit(Path(__file__).resolve().parent)
    return f"{NAME} {package_version()}" + ("" if commit is None else f" ({commit})")
