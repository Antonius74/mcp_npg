# Copyright 2026 UCP Authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tests for the server-to-server gate in front of the MCP tools.

The middleware is driven directly with hand-made ASGI scopes: no server, no
socket, no MCP session. What is asserted is only what the gate decides - let
the request through, or answer 401 - and the reason it reports, because that
reason is what tells apart two failures that look identical from outside: a
token that expired and one minted by a clock running ahead.
"""

import asyncio
import base64
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from merchant_mcp.s2s_auth import S2SAuthMiddleware

_AUDIENCE = "merchant-mcp"
_ISSUER = "ucp-business-agent"


def _b64_public(key) -> str:
    return base64.b64encode(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    ).decode("ascii")


@pytest.fixture(scope="module")
def keys():
    """Two key pairs: the second signs a token that must be refused."""
    return (
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
    )


class _Spy:
    """The app behind the gate: records whether it was reached."""

    def __init__(self):
        self.calls = 0

    async def __call__(self, scope, receive, send):
        self.calls += 1
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"tools"})


@pytest.fixture
def gate(monkeypatch, keys):
    private, _ = keys
    monkeypatch.setenv("S2S_JWT_PUBLIC_KEY", _b64_public(private))
    monkeypatch.delenv("S2S_AUDIENCE_MERCHANT", raising=False)
    monkeypatch.delenv("S2S_JWT_ISSUER", raising=False)
    spy = _Spy()
    return S2SAuthMiddleware(spy), spy


def _token(private, *, aud=_AUDIENCE, iss=_ISSUER, iat_shift=0, ttl=300):
    issued = int(time.time()) + iat_shift
    return jwt.encode(
        {"iss": iss, "sub": iss, "aud": aud, "iat": issued, "exp": issued + ttl},
        private,
        algorithm="RS256",
    )


def _http_scope(token=None):
    headers = []
    if token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode("latin-1")))
    return {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "headers": headers,
        "scheme": "http",
        "server": ("127.0.0.1", 8082),
        "client": ("127.0.0.1", 50000),
    }


def _drive(middleware, scope):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    return sent


def _status(sent):
    return sent[0]["status"]


def _reason(sent):
    body = b"".join(m.get("body", b"") for m in sent)
    return json.loads(body)["reason"]


def test_a_valid_token_reaches_the_tools(gate, keys):
    middleware, spy = gate
    private, _ = keys

    sent = _drive(middleware, _http_scope(_token(private)))

    assert _status(sent) == 200
    assert spy.calls == 1


def test_no_header_is_refused(gate):
    middleware, spy = gate

    sent = _drive(middleware, _http_scope())

    assert _status(sent) == 401
    assert _reason(sent) == "missing_token"
    # The whole point: without a credential the tools are unreachable.
    assert spy.calls == 0


def test_an_expired_token_is_refused(gate, keys):
    middleware, spy = gate
    private, _ = keys

    sent = _drive(middleware, _http_scope(_token(private, iat_shift=-600)))

    assert _status(sent) == 401
    assert _reason(sent) == "token_expired"
    assert spy.calls == 0


def test_a_token_from_a_clock_running_ahead_is_told_apart(gate, keys):
    # From the outside this looks like an expired token, but the cause is the
    # opposite: not an old token, a clock running ahead. Reporting it as
    # "token_expired" would send debugging to the wrong place.
    middleware, spy = gate
    private, _ = keys

    sent = _drive(middleware, _http_scope(_token(private, iat_shift=120)))

    assert _status(sent) == 401
    assert _reason(sent) == "token_not_yet_valid"
    assert spy.calls == 0


def test_a_small_clock_drift_is_tolerated(gate, keys):
    # The flip side: a few seconds of drift must not break anything, or the
    # gate becomes a source of intermittent 401s.
    middleware, spy = gate
    private, _ = keys

    sent = _drive(middleware, _http_scope(_token(private, iat_shift=5)))

    assert _status(sent) == 200
    assert spy.calls == 1


def test_a_token_for_the_knowledge_graph_is_refused(gate, keys):
    # This prevents replaying here (where a card is charged) a token
    # captured on the catalog leg.
    middleware, spy = gate
    private, _ = keys

    sent = _drive(middleware, _http_scope(_token(private, aud="kg-mcp")))

    assert _status(sent) == 401
    assert _reason(sent) == "wrong_audience"
    assert spy.calls == 0


def test_a_token_from_another_issuer_is_refused(gate, keys):
    middleware, spy = gate
    private, _ = keys

    sent = _drive(middleware, _http_scope(_token(private, iss="qualcun-altro")))

    assert _status(sent) == 401
    assert _reason(sent) == "wrong_issuer"
    assert spy.calls == 0


def test_a_token_signed_with_another_key_is_refused(gate, keys):
    # The property bought with asymmetric keys: the verifier cannot forge,
    # and anyone else's signature does not pass.
    middleware, spy = gate
    _, intruder = keys

    sent = _drive(middleware, _http_scope(_token(intruder)))

    assert _status(sent) == 401
    assert _reason(sent) == "invalid_token"
    assert spy.calls == 0


def test_the_401_carries_a_bearer_challenge(gate):
    middleware, _ = gate

    sent = _drive(middleware, _http_scope())

    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in sent[0]["headers"]}
    assert headers["www-authenticate"].startswith("Bearer")


def test_non_http_scopes_pass_through_untouched(gate):
    # "lifespan" is how FastMCP starts and stops the session manager: if the
    # gate intercepted it, the server would not start at all.
    middleware, spy = gate

    _drive(middleware, {"type": "lifespan"})

    assert spy.calls == 1


def test_a_missing_public_key_fails_at_construction(monkeypatch):
    monkeypatch.delenv("S2S_JWT_PUBLIC_KEY", raising=False)

    with pytest.raises(RuntimeError, match="must set the public key"):
        S2SAuthMiddleware(_Spy())
