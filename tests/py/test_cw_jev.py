"""cw Jev effort pick: a sure high stays high, an unsure high runs at medium (port of tests/cw.sh, Jev section)."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")


@dataclass
class Jev:
    url: str
    high: int = 90
    hits: list[str] = field(default_factory=list[str])


@pytest.fixture
def jev() -> Iterator[Jev]:
    state = Jev(url="")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002  # pyright: ignore[reportImplicitOverride]
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            state.hits.append(self.rfile.read(length).decode("utf-8"))
            probs = {"low": 0, "medium": (100 - state.high) / 100, "high": state.high / 100}
            body = json.dumps({"answers": {"effort": {"choice": "high", "probabilities": probs}}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            _ = self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    state.url = f"http://127.0.0.1:{server.server_address[1]}/decisions"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def run_coder(env: Env, jev: Jev, *, high: int, enabled: str = "1") -> None:
    jev.high = high
    r = env.run(
        "cw",
        "coder",
        stdin="x",
        env={"CW_JEV": enabled, "OPENROUTER_API_KEY": "x", "CW_JEV_URL": jev.url},
    )
    assert r.rc == OK


def test_exported_key_cannot_enable_jev_when_cw_jev_is_0(env: Env, jev: Jev) -> None:
    run_coder(env, jev, high=90, enabled="0")
    assert jev.hits == []
    assert "medium" in env.args()
    assert "high" not in env.args()


def test_jev_sure_high_stays_high(env: Env, jev: Jev) -> None:
    run_coder(env, jev, high=90)
    assert len(jev.hits) == 1
    assert "high" in env.args()


def test_jev_unsure_high_runs_at_medium(env: Env, jev: Jev) -> None:
    run_coder(env, jev, high=60)
    assert len(jev.hits) == 1
    assert "medium" in env.args()
    assert "high" not in env.args()


def test_meta_keeps_jevs_own_pick(env: Env, jev: Jev) -> None:
    run_coder(env, jev, high=60)
    metas = list(env.logs.glob("*.meta"))
    assert len(metas) == 1
    meta = json.loads(metas[0].read_text(encoding="utf-8"))
    assert (meta["effort_jev"], meta["effort"]) == ("high", "medium")
