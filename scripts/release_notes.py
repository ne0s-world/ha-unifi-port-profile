"""Check that a tag matches the integration, and print its release notes.

Usage: python scripts/release_notes.py v1.2.3
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = "custom_components/unifi_port_profile/manifest.json"
TAG = re.compile(r"v(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)")


class ReleaseError(Exception):
    """The repository is not ready for this release."""


def release_notes(tag: str, root: Path = ROOT) -> str:
    """Return the section of the changelog for a tag."""
    if not (match := TAG.fullmatch(tag)):
        raise ReleaseError(f"{tag} is no tag of the form v1.2.3")
    version = match[1]
    manifest = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    if manifest["version"] != version:
        raise ReleaseError(f"The manifest has version {manifest['version']}")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    section = re.search(
        rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}\n(.*?)(?=^## |\Z)",
        changelog,
        re.MULTILINE | re.DOTALL,
    )
    if not section or not (notes := section[1].strip()):
        raise ReleaseError(f"The changelog has no dated section for {version}")
    return notes


def main() -> int:
    """Run the check for the tag on the command line."""
    if len(sys.argv) != 2:  # noqa: PLR2004 - program and tag
        sys.stderr.write("Usage: release_notes.py v1.2.3\n")
        return 2
    try:
        notes = release_notes(sys.argv[1])
    except ReleaseError as err:
        sys.stderr.write(f"{err}\n")
        return 1
    sys.stdout.write(f"{notes}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
