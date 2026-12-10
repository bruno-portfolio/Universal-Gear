"""Tests for the package metadata."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

import universal_gear


@pytest.mark.offline
def test_version_matches_pyproject():
    with (Path(__file__).parents[1] / "pyproject.toml").open("rb") as f:
        project = tomllib.load(f)["project"]

    assert universal_gear.__version__ == project["version"]
