"""Tests for the check before a release."""

import json
from pathlib import Path

import pytest

from scripts import release_notes as module
from scripts.release_notes import MANIFEST, ReleaseError, main, release_notes

CHANGELOG = """# Changelog

## [Unreleased]

## [1.2.0] - 2030-01-02

### Added

- Something.

## [1.1.0] - 2030-01-01

- Older.

## [1.0.0]

- Without a date.

## [0.9.0] - 2029-01-01
"""


def repository(root: Path, version: str) -> Path:
    """Create the files the check reads."""
    manifest = root / MANIFEST
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"version": version}), encoding="utf-8")
    (root / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    return root


def test_notes(tmp_path: Path) -> None:
    """Only the section of the version is returned."""
    assert release_notes("v1.2.0", repository(tmp_path, "1.2.0")) == (
        "### Added\n\n- Something."
    )


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("1.2.0", "1.2.0"),
        ("v1.2", "1.2"),
        ("v1.2.0", "1.1.0"),
        ("v1.0.0", "1.0.0"),
        ("v0.9.0", "0.9.0"),
        ("v1.2.0-beta.1", "1.2.0-beta.1"),
    ],
)
def test_not_ready(tmp_path: Path, tag: str, version: str) -> None:
    """Wrong tags and missing notes stop the release."""
    with pytest.raises(ReleaseError):
        release_notes(tag, repository(tmp_path, version))


def test_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The exit code tells the workflow whether to continue."""
    root = repository(tmp_path, "1.1.0")
    monkeypatch.setattr(module, "release_notes", lambda tag: release_notes(tag, root))
    for arguments, expected in (([], 2), (["v1.2.0"], 1), (["v1.1.0"], 0)):
        monkeypatch.setattr("sys.argv", ["release_notes.py", *arguments])
        assert main() == expected
    assert capsys.readouterr().out == "- Older.\n"
