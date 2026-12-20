"""
Check a tag may be released, and write its release notes.

    python .github/scripts/check_release.py v1.5.0-b1 notes.md

A beta is vX.Y.Z-bN and a release vX.Y.Z; nothing else is accepted. The manifest
must carry the same version, and CHANGELOG.MD a section for X.Y.Z, which becomes
the notes. Prints "beta" or "release".
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "custom_components" / "octopus_evse_iog_manager" / "manifest.json"
CHANGELOG = ROOT / "CHANGELOG.MD"

BETA_INTRO = """\
**This is a beta.** HACS offers it only if you have turned on its Pre-release switch
for this integration. The README says how to join, and how to go back.

"""


def check_release(tag: str, manifest_version: str, changelog: str) -> tuple[str, str]:
    """Return ("beta" or "release", the notes). Raises ValueError if not releasable."""
    match = re.fullmatch(r"v(\d+\.\d+\.\d+)(-b[1-9]\d*)?", tag)
    if not match:
        raise ValueError(f"{tag}: expected vX.Y.Z for a release or vX.Y.Z-bN for a beta")
    if tag != f"v{manifest_version}":
        raise ValueError(f"{tag}: manifest.json says {manifest_version}")

    version, beta = match.groups()
    section = re.search(
        rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|^\[[^\]]+\]: |\Z)",
        changelog,
        re.MULTILINE | re.DOTALL,
    )
    if not section or not section.group(1).strip():
        raise ValueError(f"{tag}: CHANGELOG.MD has no section for {version}")
    if not beta and "unreleased" in section.group(0).splitlines()[0].lower():
        raise ValueError(f"{tag}: CHANGELOG.MD still says {version} is unreleased")

    notes = section.group(1).strip() + "\n"
    return ("beta", BETA_INTRO + notes) if beta else ("release", notes)


def main() -> None:
    tag, notes_path = sys.argv[1:]
    try:
        kind, notes = check_release(
            tag,
            json.loads(MANIFEST.read_text(encoding="utf-8"))["version"],
            CHANGELOG.read_text(encoding="utf-8"),
        )
    except ValueError as err:
        sys.exit(str(err))
    Path(notes_path).write_text(notes, encoding="utf-8")
    print(kind)


if __name__ == "__main__":
    main()
