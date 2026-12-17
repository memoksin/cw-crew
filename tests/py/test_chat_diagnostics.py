"""Only allowlisted diagnostics cross the chat transport boundary."""

from __future__ import annotations

import contextlib
import http.client
import json
import socket
import ssl
from unittest.mock import patch

import pytest

from cwcrew import profiles
from cwcrew.providers import chat
from tests.py.test_paid_profiles import PROFILE, SECRET

CHAT = {**PROFILE, "base_url": "https://example.test/v1", "protocol": "chat_completions", "chat_bridge": True}
REQUEST = {"input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": SECRET}]}]}
CHOICE = {"finish_reason": "stop", "message": {"content": "ok"}}
USAGE = {"prompt_tokens": 2, "completion_tokens": 1}
REPLY = {"choices": [CHOICE], "usage": USAGE}


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (b"bad json", "response_json"),
        (
            {
                **REPLY,
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "tool_calls": [
                                {"id": "a", "function": {"name": "read", "arguments": "{}"}},
                                {"id": "b", "function": {"name": "read", "arguments": "{}"}},
                            ]
                        },
                    }
                ],
            },
            "response_shape",
        ),
        ([], "response_shape"),
        ({"choices": []}, "response_shape"),
        ({"error": {"message": SECRET}}, "upstream_error"),
        ({"choices": [{"error": {"message": SECRET}, "finish_reason": "error"}]}, "upstream_error"),
        ({"choices": [{**CHOICE, "finish_reason": "length"}]}, "finish_length"),
        ({"choices": [{**CHOICE, "finish_reason": SECRET}]}, "finish_invalid"),
        ({"choices": [{**CHOICE, "message": {"content": None}}], "usage": USAGE}, "response_shape"),
        ({"choices": [CHOICE]}, "usage_missing"),
        ({**REPLY, "usage": {"prompt_tokens": -1, "completion_tokens": 1}}, "usage_invalid"),
        ({**REPLY, "usage": {**USAGE, "prompt_tokens_details": {"cached_tokens": -1}}}, "usage_invalid"),
        (TimeoutError(SECRET), "timeout"),
        (socket.gaierror(SECRET), "dns"),
        (ssl.SSLError(SECRET), "tls"),
        (ssl.SSLCertVerificationError(SECRET), "tls_verify"),
        (ConnectionRefusedError(SECRET), "connection"),
    ],
)
def test_failure_codes(reply: object, code: str) -> None:
    profile = profiles.parse({"local": CHAT}, ())["local"]
    with patch("http.client.HTTPSConnection") as client:
        response = client.return_value.getresponse.return_value
        response.status = 200
        if isinstance(reply, Exception):
            client.return_value.request.side_effect = reply
        else:
            response.read.return_value = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        with pytest.raises(chat.ChatError) as failure:
            _ = chat.forward(profile, SECRET, "test", json.dumps(REQUEST).encode(), 1)
    assert failure.value.code == code
    assert SECRET not in str(failure.value)


@pytest.mark.parametrize("details", [None, {"cached_tokens": None}])
@pytest.mark.parametrize("requested", [None, 16, 128])
def test_optional_details_and_cap(details: object, requested: int | None) -> None:
    reply: dict[str, object] = {**REPLY, "usage": {**USAGE, "prompt_tokens_details": details}}
    completed = json.loads(chat.events(reply).splitlines()[-2][6:])
    assert completed["type"] == "response.completed"
    assert completed["response"]["usage"]["input_tokens_details"]["cached_tokens"] == 0
    cap = 32
    profile = profiles.parse({"local": {**CHAT, "max_output_tokens": cap}}, ())["local"]
    with patch("http.client.HTTPSConnection") as client:
        response = client.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(reply).encode()
        body = REQUEST if requested is None else {**REQUEST, "max_output_tokens": requested}
        _ = chat.forward(profile, SECRET, "test", json.dumps(body).encode(), 1)
        assert json.loads(client.return_value.request.call_args.args[2])["max_tokens"] == min(cap, requested or cap)


@pytest.mark.parametrize(
    "body",
    [
        b"{",
        b"{}",
        b'{"input":"bad"}',
        b'{"input":[{}]}',
        b'{"input":[{"type":"message","role":"user","content":[{"type":"input_image"}]}]}',
    ],
)
def test_bad_request_stays_local(body: bytes) -> None:
    profile = profiles.parse({"local": CHAT}, ())["local"]
    with patch("http.client.HTTPSConnection") as client, pytest.raises(chat.ChatError) as failure:
        _ = chat.forward(profile, SECRET, "test", body, 1)
    client.assert_not_called()
    assert failure.value.code == "client_payload"


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 429, 500, 502, 503])
def test_upstream_http_status(status: int, capsys: pytest.CaptureFixture[str]) -> None:
    profile = profiles.parse({"local": CHAT}, ())["local"]
    with patch("http.client.HTTPSConnection") as client, chat.bridge(profile, SECRET, "test", 2) as (target, token):
        remote = client.return_value.getresponse.return_value
        remote.status = status
        remote.read.return_value = SECRET.encode()
        with contextlib.closing(http.client.HTTPConnection(target.base_url.split("/")[2], timeout=2)) as conn:
            conn.request("POST", "/v1/responses", json.dumps(REQUEST), {"Authorization": f"Bearer {token}"})
            response = conn.getresponse()
            assert response.status == status
            assert json.loads(response.read()) == {"error": {"message": f"chat_error=upstream_http_{status}"}}
        remote.read.assert_not_called()
    assert capsys.readouterr().err == f"cw: chat_error=upstream_http_{status}\n"


@pytest.mark.parametrize("cap", [0, -1, True, 3.2, None, "5"])
def test_cap_is_positive_integer_only(cap: object) -> None:
    assert profiles.parse({"local": {**CHAT, "max_output_tokens": 1}}, ())["local"].max_output_tokens == 1
    with pytest.raises(ValueError, match=r"^$"):
        _ = profiles.parse({"local": {**CHAT, "max_output_tokens": cap}}, ())


def test_oversized_reply_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = profiles.parse({"local": CHAT}, ())["local"]
    body = json.dumps(REPLY).encode()
    monkeypatch.setattr(chat, "MAX_BYTES", len(body) - 1)
    with patch("http.client.HTTPSConnection") as client:
        response = client.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = body
        with pytest.raises(chat.ChatError) as failure:
            _ = chat.forward(profile, SECRET, "test", json.dumps(REQUEST).encode(), 1)
    assert failure.value.code == "response_size"
