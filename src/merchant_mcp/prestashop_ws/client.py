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

"""HTTP transport for the PrestaShop 8 Webservice API (``/api``).

Constraints from the official documentation (devdocs 8, "Webservice API"):

* Single gateway: "All webservice APIs are accessible through the ``/api/``
  gateway" (reference).
* Auth: HTTP Basic with the API key as username and **no password** ("The
  username is the authentication key you created and there is no password to
  enter", getting-started).
* JSON output via ``output_format=JSON``, but **XML-only input**: "As of
  PrestaShop 8.1, the Webservice is only able to output JSON, it cannot read
  JSON inputs" (getting-started). Hence the two serializations.
* Lists: ``display``, ``filter[field]``, ``sort``, ``limit`` parameters
  (cheat-sheet).
* Multishop: ``id_shop`` parameter (cheat-sheet).
"""

from __future__ import annotations

import logging
from typing import Any
from xml.sax.saxutils import escape

import httpx

logger = logging.getLogger(__name__)


class WsError(RuntimeError):
    """Application error from the Webservice API.

    Carries the response body: the webservice answers with
    ``{"errors":[{"code":…,"message":…}]}`` and without it a 500 says nothing
    about what was rejected.
    """

    def __init__(self, message: str, *, status: int = 0, body: str = ""):
        super().__init__(f"{message}: {body[:500]}" if body else message)
        self.status = status
        self.body = body


class WsClient:
    """Client for the PrestaShop ``/api`` resources."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        id_lang: int = 1,
        id_shop: int | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._base = base_url.rstrip("/") + "/api"
        self.id_lang = id_lang
        self._id_shop = id_shop
        self._http = httpx.Client(timeout=timeout, auth=(api_key, ""))

    # ---------------------------------------------------------------- read

    def get(self, resource: str, id_resource: int | str, **params: Any) -> dict:
        """Read a single resource. Returns the inner node, already unwrapped."""
        data = self._request("GET", f"/{resource}/{id_resource}", params=params)
        if not data:
            raise WsError(f"{resource}/{id_resource} not found")
        return _unwrap_single(data)

    def list(self, resource: str, *, node: str | None = None, **params: Any) -> list[dict]:
        """List a resource. Defaults to ``display=full`` (otherwise the
        webservice returns only ids/xlinks).

        ``node`` is needed when the response key differs from the path:
        ``/api/search`` answers ``{"products": […], "categories": […]}``.
        Verified on PrestaShop 8.
        """
        params.setdefault("display", "full")
        data = self._request("GET", f"/{resource}", params=params)
        return _unwrap_list(data, node or resource)

    # --------------------------------------------------------------- write

    def create(self, resource: str, node: str, fields: dict, **params: Any) -> int:
        """POST a resource. Returns the created id."""
        body = _to_xml(node, fields)
        data = self._request("POST", f"/{resource}", params=params, xml=body)
        created = _unwrap_single(data)
        return int(created["id"])

    # ------------------------------------------------------------ internal

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        xml: str | None = None,
    ) -> dict:
        query = dict(params or {})
        query["output_format"] = "JSON"
        if self._id_shop is not None:
            query.setdefault("id_shop", self._id_shop)

        headers = {"Content-Type": "text/xml; charset=utf-8"} if xml else {}
        response = self._http.request(
            method,
            f"{self._base}{path}",
            params=query,
            content=xml.encode("utf-8") if xml else None,
            headers=headers,
        )
        if response.status_code == 404:
            return {}
        if response.status_code >= 400:
            logger.error("WS %s %s -> %s: %s", method, path, response.status_code, response.text)
            raise WsError(
                f"{method} {path} -> {response.status_code}",
                status=response.status_code,
                body=response.text,
            )
        if not response.content:
            return {}
        return response.json()

    def close(self) -> None:
        self._http.close()


# ----------------------------------------------------------------- helper


def _unwrap_single(data: dict) -> dict:
    """``{"order": {...}}`` -> ``{...}``."""
    if len(data) == 1:
        (value,) = data.values()
        if isinstance(value, dict):
            return value
        if isinstance(value, list) and value:
            return value[0]
    return data


def _unwrap_list(data: object, resource: str) -> list[dict]:
    """``{"products": [...]}`` -> ``[...]``. Empty list if the key is
    missing: a ``filter`` with no results gets a 200 with an empty body.

    ``data`` may not be a dict: the ``search`` resource returns a bare array.
    Verified on PrestaShop 8.
    """
    if not data:
        return []
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    value = data.get(resource)
    if value is None and len(data) == 1:
        (value,) = data.values()
    if value is None and len(data) > 1:
        # Several keys and none matches: picking one at random would be worse
        # than returning empty, because it would hide the error.
        logger.warning(
            "response has keys %s, none is %r: pass node= to list()",
            sorted(data),
            resource,
        )
    if isinstance(value, dict):
        return [value]
    return value or []


def _to_xml(node: str, fields: dict) -> str:
    """Serialize the XML body as ``<prestashop><node>…``.

    A list value means "repeat the tag": ``{"order_rows": {"order_row":
    [a, b]}}`` produces two ``<order_row>`` inside ``<order_rows>``.
    """
    body = "".join(_element(k, v) for k, v in fields.items())
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<prestashop xmlns:xlink="http://www.w3.org/1999/xlink">'
        f"<{node}>{body}</{node}>"
        "</prestashop>"
    )


def _element(tag: str, value: Any) -> str:
    if isinstance(value, dict):
        inner = "".join(_element(k, v) for k, v in value.items())
        return f"<{tag}>{inner}</{tag}>"
    if isinstance(value, list):
        return "".join(_element(tag, item) for item in value)
    if value is None:
        return f"<{tag}></{tag}>"
    if isinstance(value, bool):
        value = 1 if value else 0
    # No newlines/indentation inside tags: "Make sure your content does not
    # include any formatting (\n, \t, …) in the xml tags, otherwise, it can
    # break your resource" (getting-started).
    return f"<{tag}>{escape(str(value))}</{tag}>"
