from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cwcrew import platform as plat
from tests.py.harness import wait_for

POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX behavior")
WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="Windows behavior")

# Child starts a grandchild, prints its pid, then both idle.
TREE = (
    "import subprocess, sys\n"
    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "print(g.pid, flush=True)\n"
    "g.wait()\n"
)


def start_tree() -> tuple[subprocess.Popen[str], int]:
    proc = plat.spawn([sys.executable, "-c", TREE], stdout=subprocess.PIPE)
    assert proc.stdout is not None
    return proc, int(proc.stdout.readline())


def test_spawn_kill_tree_stops_child_and_grandchild() -> None:
    proc, grandchild = start_tree()
    assert plat.is_alive(proc.pid)
    assert plat.is_alive(grandchild)
    assert plat.kill_tree(proc.pid, grace=2) is True
    wait_for(lambda: not plat.is_alive(grandchild), what="grandchild gone")
    wait_for(lambda: proc.poll() is not None, what="child gone")
    assert proc.stdout is not None
    proc.stdout.close()


@POSIX_ONLY
def test_spawn_puts_child_in_its_own_group() -> None:
    assert sys.platform != "win32"
    proc, grandchild = start_tree()
    try:
        assert os.getpgid(proc.pid) == proc.pid != os.getpgrp()
        assert os.getpgid(grandchild) == proc.pid
    finally:
        _ = plat.kill_tree(proc.pid, grace=2)
        _ = proc.wait(timeout=10)
        assert proc.stdout is not None
        proc.stdout.close()


@POSIX_ONLY
def test_kill_tree_escalates_to_kill_when_term_is_ignored() -> None:
    code = (
        "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint('up', flush=True)\ntime.sleep(60)\n"
    )
    proc = plat.spawn([sys.executable, "-c", code], stdout=subprocess.PIPE)
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "up"
    assert plat.kill_tree(proc.pid, grace=0.2) is True
    wait_for(lambda: proc.poll() is not None, what="child killed")
    proc.stdout.close()


def test_kill_tree_of_a_missing_process_is_false() -> None:
    proc = plat.spawn([sys.executable, "-c", "pass"])
    _ = proc.wait(timeout=30)
    assert plat.kill_tree(proc.pid, grace=0.1) is False


def test_spawn_passes_cwd_and_env(tmp_path: Path) -> None:
    code = "import os; print(os.getcwd(), os.environ['CW_X'])"
    proc = plat.spawn(
        [sys.executable, "-c", code], cwd=tmp_path, env={**os.environ, "CW_X": "v"}, stdout=subprocess.PIPE
    )
    out, _ = proc.communicate(timeout=30)
    cwd, value = out.split()
    assert Path(cwd).resolve() == tmp_path.resolve()
    assert value == "v"


def test_is_alive() -> None:
    assert plat.is_alive(os.getpid())
    proc = plat.spawn([sys.executable, "-c", "pass"])
    _ = proc.wait(timeout=30)
    wait_for(lambda: not plat.is_alive(proc.pid), what="exited pid not alive")


def test_parent_pid_and_command_of_self() -> None:
    assert plat.parent_pid(os.getpid()) == os.getppid()
    cmd = plat.command_of(os.getpid())
    assert cmd is not None
    assert "python" in cmd.lower() or "pytest" in cmd.lower()


def test_parent_pid_and_command_of_missing_are_none() -> None:
    proc = plat.spawn([sys.executable, "-c", "pass"])
    _ = proc.wait(timeout=30)
    wait_for(lambda: plat.parent_pid(proc.pid) is None, what="pid gone from the process table")
    assert plat.command_of(proc.pid) is None


def test_ancestors_of_self_start_at_the_parent() -> None:
    chain = plat.ancestors(os.getpid())
    assert chain[0] == os.getppid()
    assert len(set(chain)) == len(chain)
    assert all(p > 1 for p in chain)


def test_ancestors_of_child_include_this_process() -> None:
    code = (
        "import sys, os; sys.path.insert(0, '.')\nfrom cwcrew import platform as p\nprint(*p.ancestors(os.getpid()))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60)  # noqa: S603
    assert os.getpid() in [int(x) for x in out.stdout.split()]


def test_ancestors_of_missing_is_empty() -> None:
    proc = plat.spawn([sys.executable, "-c", "pass"])
    _ = proc.wait(timeout=30)
    wait_for(lambda: plat.parent_pid(proc.pid) is None, what="pid gone")
    assert plat.ancestors(proc.pid) == []


def test_age_seconds(tmp_path: Path) -> None:
    f = tmp_path / "f"
    _ = f.write_text("x", encoding="utf-8")
    now = time.time()
    os.utime(f, (now - 100, now - 100))
    age = plat.age_seconds(f)
    assert age is not None
    assert 99 <= age < 130  # noqa: PLR2004
    assert plat.age_seconds(tmp_path / "missing") is None


def test_is_fresh(tmp_path: Path) -> None:
    f = tmp_path / "f"
    _ = f.write_text("x", encoding="utf-8")
    now = time.time()
    os.utime(f, (now - 100, now - 100))
    assert plat.is_fresh(f, 600)
    assert not plat.is_fresh(f, 10)
    assert not plat.is_fresh(tmp_path / "missing", 600)


def test_atomic_write_replaces_and_leaves_no_temp(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    plat.atomic_write(f, "one")
    plat.atomic_write(f, "two\r\nthree")
    assert f.read_bytes() == b"two\r\nthree"
    assert [p.name for p in tmp_path.iterdir()] == ["a.txt"]


def test_atomic_write_error_cleans_temp(tmp_path: Path) -> None:
    target = tmp_path / "dir"
    target.mkdir()
    with pytest.raises(OSError):  # noqa: PT011 - the OS error differs per platform
        plat.atomic_write(target, "x")
    assert [p.name for p in tmp_path.iterdir()] == ["dir"]


def test_atomic_write_missing_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        plat.atomic_write(tmp_path / "no" / "f", "x")


@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",))))
def test_atomic_write_round_trip(text: str) -> None:
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "f"
        plat.atomic_write(f, text)
        assert f.read_bytes().decode("utf-8") == text


@pytest.mark.parametrize(
    ("given_path", "want"),
    [
        ("/c/x/y", "C:\\x\\y"),
        ("/C/x", "C:\\x"),
        ("/d", "D:\\"),
        ("/d/", "D:\\"),
        ("/usr/bin", "/usr/bin"),
        ("C:\\x", "C:\\x"),
        ("rel/path", "rel/path"),
    ],
)
def test_msys_to_windows(given_path: str, want: str) -> None:
    assert plat.msys_to_windows(given_path) == want


@given(st.text())
def test_msys_to_windows_total(p: str) -> None:
    assert isinstance(plat.msys_to_windows(p), str)


@POSIX_ONLY
@given(st.text())
def test_to_native_path_is_identity_on_posix(p: str) -> None:
    assert plat.to_native_path(p) == p


@WINDOWS_ONLY
def test_to_native_path_converts_on_windows() -> None:
    assert plat.to_native_path("/c/x") == "C:\\x"


def test_has_sandbox_exec(monkeypatch: pytest.MonkeyPatch) -> None:
    assert plat.has_sandbox_exec() == (sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists())

    def no_which(_name: str) -> None:
        return None

    monkeypatch.setattr(plat.shutil, "which", no_which)
    assert plat.has_sandbox_exec() is False


@POSIX_ONLY
def test_ps_failure_raises_named_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["ps"], 2, "", "bad")

    monkeypatch.setattr(plat, "run", boom)
    with pytest.raises(plat.PlatformError, match="bad"):
        _ = plat.parent_pid(1234)


def _fake_ps(monkeypatch: pytest.MonkeyPatch, rc: int, out: str) -> None:
    def run(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["ps"], rc, out, "")

    monkeypatch.setattr(plat, "run", run)


def test_ps_row_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_ps(monkeypatch, 0, "  42 /usr/bin/python3 -m x  --flag \n")
    assert plat.parent_pid(7) == 42  # noqa: PLR2004
    assert plat.command_of(7) == "/usr/bin/python3 -m x  --flag"


def test_ps_missing_process_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_ps(monkeypatch, 1, "")
    assert plat.parent_pid(7) is None
    assert plat.command_of(7) is None


@given(st.dictionaries(st.integers(2, 50), st.integers(0, 50), max_size=30), st.integers(2, 50))
def test_ancestors_terminates_without_repeats(table: dict[int, int], start: int) -> None:
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(plat, "parent_pid", table.get)
        chain = plat.ancestors(start)
    assert len(set(chain)) == len(chain)
    assert start not in chain
    assert all(p > 1 for p in chain)


@POSIX_ONLY
def test_kill_stops_one_process_and_reports_a_missing_one() -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert plat.kill(proc.pid) is True
        assert proc.wait(timeout=10) != 0
        assert plat.kill(proc.pid) is False
    finally:
        if proc.poll() is None:
            proc.kill()


def test_is_null_device(tmp_path: Path) -> None:
    with open(os.devnull, "w") as null, (tmp_path / "f").open("w") as regular:  # noqa: PTH123
        assert plat.is_null_device(null.fileno())
        assert not plat.is_null_device(regular.fileno())


def test_taskkill_outcome_tolerates_a_child_that_exited_mid_kill() -> None:
    gone = "ERROR: The process with PID 8 (child process of PID 6) could not be terminated."
    assert plat.taskkill_outcome(6, 0, "", alive=False) is True
    assert plat.taskkill_outcome(6, 128, "not found", alive=False) is False
    assert plat.taskkill_outcome(6, 255, gone, alive=False) is True
    with pytest.raises(plat.PlatformError, match="could not be terminated"):
        _ = plat.taskkill_outcome(6, 255, gone, alive=True)
