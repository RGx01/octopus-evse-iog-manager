"""A beta must never be published as a release: HACS would offer it to everyone."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_release", _ROOT / ".github" / "scripts" / "check_release.py"
)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
check_release = _module.check_release

CHANGELOG = """# Changelog

## [1.5.0] - {date}

### Added
- New.

## [1.4.4] - 2026-07-17

- Old.

[1.5.0]: https://example.com
[1.4.4]: https://example.com
"""
DATED = CHANGELOG.format(date="2026-12-20")
UNRELEASED = CHANGELOG.format(date="Unreleased")


def test_beta():
    kind, notes = check_release("v1.5.0-b12", "1.5.0-b12", UNRELEASED)
    assert kind == "beta"
    assert "This is a beta" in notes
    assert notes.endswith("- New.\n")


def test_release():
    assert check_release("v1.5.0", "1.5.0", DATED) == ("release", "### Added\n- New.\n")


def test_last_section_stops_before_the_links():
    assert check_release("v1.4.4", "1.4.4", DATED) == ("release", "- Old.\n")


@pytest.mark.parametrize(
    ("tag", "manifest", "changelog"),
    [
        ("v1.5.0", "1.5.0-b1", DATED),
        ("v1.5.0-b2", "1.5.0-b1", DATED),
        ("v1.5.0b1", "1.5.0b1", DATED),
        ("v1.5.0-beta.1", "1.5.0-beta.1", DATED),
        ("v1.5.0-b0", "1.5.0-b0", DATED),
        ("1.5.0", "1.5.0", DATED),
        ("v1.6.0", "1.6.0", DATED),
        ("v1.5.0", "1.5.0", UNRELEASED),
    ],
)
def test_refused(tag, manifest, changelog):
    with pytest.raises(ValueError):
        check_release(tag, manifest, changelog)


def test_this_tree_can_be_tagged():
    """The manifest's version has a changelog section, so its tag would publish."""
    version = json.loads(_module.MANIFEST.read_text())["version"]
    changelog = _module.CHANGELOG.read_text()
    if "-b" not in version:
        changelog = changelog.replace("Unreleased", "2026-01-01")
    check_release(f"v{version}", version, changelog)
