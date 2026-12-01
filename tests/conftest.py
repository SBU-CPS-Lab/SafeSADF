"""Shared test fixtures.

Tests marked ``sdf3`` call the SDF3 tools. Without them these tests fail with
an explanation instead of being skipped, so that a missing tool cannot pass
for a passing test; deselect them explicitly with ``pytest -m "not sdf3"``.
"""
from __future__ import annotations

import pytest

from safesadf.evaluate.backend import ToolNotFound
from safesadf.evaluate.evaluator import Evaluator
from safesadf.evaluate.sdf3_backend import Sdf3Backend


@pytest.fixture(scope="session")
def sdf3_backend() -> Sdf3Backend:
    try:
        return Sdf3Backend(timeout=30.0)
    except ToolNotFound as e:
        pytest.fail(str(e), pytrace=False)


@pytest.fixture(scope="session")
def evaluator(sdf3_backend: Sdf3Backend) -> Evaluator:
    return Evaluator(sdf3_backend)
