"""doctor's pure checks: python, sandbox per platform, tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cwcrew.fleet import doctor

if TYPE_CHECKING:
    from collections.abc import Callable


def has(*present: str) -> Callable[[str], str | None]:
    def which(binary: str) -> str | None:
        return f"/bin/{binary}" if binary in present else None

    return which


def test_python_version() -> None:
    assert doctor.python_check((3, 11, 0)).level == "OK"
    assert doctor.python_check((3, 10, 9)).level == "FAIL"


def test_sandbox_per_platform() -> None:
    assert doctor.sandbox_check("darwin", has("sandbox-exec")).level == "OK"
    assert doctor.sandbox_check("darwin", has()).level == "FAIL"
    assert doctor.sandbox_check("linux", has("bwrap", "socat")).level == "OK"
    c = doctor.sandbox_check("linux", has("bwrap"))
    assert c.level == "FAIL"
    assert "socat" in c.detail
    assert doctor.sandbox_check("win32", has()).level == "FAIL"


def test_tool_check() -> None:
    assert doctor.tool_check("definitely-not-a-binary-cw", "install it").level == "FAIL"
    assert doctor.tool_check("sh", "x", version=lambda _: "1.2").detail == "1.2"
    assert doctor.tool_check("sh", "x", version=lambda _: "").level == "WARN"
