"""Every black-box test runs once per implementation.

A test names its command with @pytest.mark.cmd("cw"). The Python run of a command not yet in MIGRATED is a
strict xfail: it must fail today, and once the command is ported the XPASS fails the suite until the command
is registered in cwcrew.cli.COMMANDS (MIGRATED is derived from it).
That keeps the port test-first and stops a half-port from hiding.
CW_TEST_IMPLS (default "bash,py") picks the implementations; Windows CI runs only "py".
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from cwcrew import cli
from tests.py.harness import IMPLS, Env

if TYPE_CHECKING:
    from pathlib import Path

# Commands whose Python implementation is complete. Phase 3 grows this; Phase 4 drops the bash impl.
MIGRATED: frozenset[str] = frozenset(cli.COMMANDS)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "cmd(name): the cw-crew command a black-box test drives")
    config.addinivalue_line("markers", "bash_only(reason): behavior only the bash impl keeps; the py run is skipped")
    config.addinivalue_line("markers", "py_only(reason): behavior the bash impl never had; the bash run is skipped")


def selected_impls() -> list[str]:
    raw = os.environ.get("CW_TEST_IMPLS", ",".join(IMPLS))
    impls = [i.strip() for i in raw.split(",") if i.strip()]
    unknown = sorted(set(impls) - set(IMPLS))
    if unknown:
        msg = f"CW_TEST_IMPLS: unknown {unknown}, valid {list(IMPLS)}"
        raise pytest.UsageError(msg)
    return impls


def impl_marks(impl: str, cmd: str, legacy_reason: str, new_reason: str) -> list[pytest.MarkDecorator]:
    if impl == "bash":
        return [pytest.mark.skip(reason=f"py only: {new_reason}")] if new_reason else []
    if impl != "py":
        return []
    if legacy_reason:
        return [pytest.mark.skip(reason=f"bash only: {legacy_reason}")]
    if cmd not in MIGRATED:
        return [pytest.mark.xfail(reason=f"{cmd} not ported yet", strict=True)]
    return []


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "impl" not in metafunc.fixturenames:
        return
    marker = metafunc.definition.get_closest_marker("cmd")
    if marker is None:
        msg = f"{metafunc.definition.nodeid}: a test using `impl` needs @pytest.mark.cmd(name)"
        raise pytest.UsageError(msg)
    cmd = str(marker.args[0])
    legacy = metafunc.definition.get_closest_marker("bash_only")
    new = metafunc.definition.get_closest_marker("py_only")
    params = [
        pytest.param(
            impl,
            id=impl,
            marks=impl_marks(impl, cmd, str(legacy.args[0]) if legacy else "", str(new.args[0]) if new else ""),
        )
        for impl in selected_impls()
    ]
    metafunc.parametrize("impl", params)


@pytest.fixture
def env(tmp_path: Path, impl: str) -> Env:
    return Env.create(tmp_path, impl)
