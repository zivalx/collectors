"""The release is consistent: version, changelog, extras and public exports."""

import sys
from pathlib import Path

import pytest

import connectors

ROOT = Path(__file__).resolve().parents[1]


def _project() -> dict:
    if sys.version_info >= (3, 11):
        import tomllib
    else:
        pytest.skip("tomllib needs Python 3.11")
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def test_version_matches_pyproject():
    assert connectors.__version__ == "0.2.0" == _project()["version"]


def test_all_extra_includes_every_connector_extra():
    extras = _project()["optional-dependencies"]
    wanted = {dep for name, deps in extras.items() if name not in ("all", "dev") for dep in deps}
    assert wanted <= set(extras["all"])


def test_changelog_has_release_entry():
    assert "## [0.2.0] - 2026-12-24" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_public_exports():
    for name in ("RateLimited", "Blocked", "SourceDown", "NotFound", "AuthFailed", "BadData",
                 "Incomplete", "SourceCoolingDown", "SourceClient", "CircuitBreaker",
                 "StatusStore", "InMemoryStatusStore", "SourceStatus", "expect", "guarded",
                 "configure", "source_statuses"):
        assert hasattr(connectors, name)
