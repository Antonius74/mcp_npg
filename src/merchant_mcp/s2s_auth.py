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

"""Server-to-server gate in front of the MCP tools: verifies the agent's JWT.

The business agent is the issuer: it signs with the RS256 private key, this
server verifies with the public key. The two packages are deployed
separately, so the contract (env var names, algorithm, expected claims) is
duplicated on purpose: if it changes, change it on both sides.

Pure ASGI middleware with a deny-by-default policy: this process serves
nothing public, only the tools, and one of them charges a card. Every HTTP
request needs a valid bearer token; there is no allowlist to keep up to date.

FastMCP's native auth is not used: ``AuthSettings`` requires ``issuer_url``
and ``resource_server_url`` and publishes OAuth protected-resource metadata,
which would describe an authorization server that does not exist.
"""

import base64
import logging
import os

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)

DEFAULT_AUDIENCE = "merchant-mcp"
DEFAULT_ISSUER = "ucp-business-agent"


_LEEWAY_SECONDS = 10


def _load_public_key() -> RSAPublicKey:
    raw = os.environ.get("S2S_JWT_PUBLIC_KEY", "").strip()
    if not raw:
        raise RuntimeError(
            "You must set the public key"
        )

    try:
        key = serialization.load_pem_public_key(base64.b64decode(raw, validate=True))
    except Exception as exc:
        raise RuntimeError(
            f"S2S_JWT_PUBLIC_KEY is not base64 PEM: {exc}"
        ) from exc

    if not isinstance(key, RSAPublicKey):
        raise RuntimeError(
            f"S2S_JWT_PUBLIC_KEY is not an RSA key ({type(key).__name__}): "
        )
    return key


def _bearer_token(scope) -> str | None:
    for key, value in scope["headers"]:
        if key == b"authorization":
            decoded = value.decode("latin-1")
            if decoded[:7].lower() == "bearer ":
                return decoded[7:].strip() or None
    return None


class S2SAuthMiddleware:

    def __init__(self, app):
        self.app = app
        self._key = _load_public_key()
        self._audience = os.getenv("S2S_AUDIENCE_MERCHANT", DEFAULT_AUDIENCE)
        self._issuer = os.getenv("S2S_JWT_ISSUER", DEFAULT_ISSUER)
        logger.info(
            "[S2S] active: audience=%s, issuer=%s, leeway %ss",
            self._audience, self._issuer, _LEEWAY_SECONDS,
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Keep platform liveness probes independent from agent credentials.
        if scope.get("path") == "/healthz":
            await self.app(scope, receive, send)
            return

        token = _bearer_token(scope)
        if token is None:
            await self._deny(scope, receive, send, "missing_token")
            return

        try:
            jwt.decode(
                token,
                self._key,
                algorithms=["RS256"],
                audience=self._audience,
                issuer=self._issuer,
                leeway=_LEEWAY_SECONDS,
            )
        except jwt.ImmatureSignatureError:
            logger.warning(
                "[S2S] token with iat more than %ss in the future: the agent's " "clock is ahead of this server", _LEEWAY_SECONDS,
            )
            await self._deny(scope, receive, send, "token_not_yet_valid")
        except jwt.ExpiredSignatureError:
            logger.info("[S2S] expired token")
            await self._deny(scope, receive, send, "token_expired")
        except jwt.InvalidAudienceError:
            logger.warning("[S2S] token intended for a different audience (expected %s)", self._audience)
            await self._deny(scope, receive, send, "wrong_audience")
        except jwt.InvalidIssuerError:
            logger.warning("[S2S] token from an unexpected issuer (expected %s)", self._issuer)
            await self._deny(scope, receive, send, "wrong_issuer")
        except jwt.InvalidTokenError as exc:
            logger.warning("[S2S] token rejected: %s", exc)
            await self._deny(scope, receive, send, "invalid_token")
        else:
            await self.app(scope, receive, send)

    @staticmethod
    async def _deny(scope, receive, send, reason: str) -> None:
        response = JSONResponse(
            {"reason": reason},
            status_code=401,
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )
        await response(scope, receive, send)
