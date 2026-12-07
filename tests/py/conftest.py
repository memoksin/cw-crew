"""Black-box tests name their command with @pytest.mark.cmd("cw") and get an isolated `env`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.py.harness import Env

if TYPE_CHECKING:
    from pathlib import Path


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "cmd(name): the cw-crew command a black-box test drives")


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env.create(tmp_path)
