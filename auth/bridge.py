"""Use the local AutoCanvas bridge without opening Chrome's cookie database."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

import requests

from .errors import CanvasAPIError


def chrome_bridge_enabled() -> bool:
    return os.environ.get("CANVAS_AUTH_MODE", "").strip().lower() == "chrome-bridge"


def chrome_bridge_origin() -> str:
    raw = os.environ.get("CANVAS_BASE_URL", "").strip().rstrip("/")
    try:
        parsed = urlsplit(raw)
        parsed.port
    except ValueError as exc:
        raise CanvasAPIError("CANVAS_BASE_URL is not a valid HTTPS origin.") from exc
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
        or parsed.password is not None or parsed.path or parsed.query or parsed.fragment
        or not re.fullmatch(r"https://[^/\s?#\\]+", raw)
    ):
        raise CanvasAPIError("Chrome bridge mode needs CANVAS_BASE_URL set to the Canvas HTTPS origin.")
    return raw


class ChromeBridge:
    def __init__(self, origin: str) -> None:
        self.origin = origin
        directory = os.environ.get("CANVAS_BRIDGE_STATE_DIR", "").strip()
        if not directory or not Path(directory).is_absolute():
            raise CanvasAPIError("Set CANVAS_BRIDGE_STATE_DIR to AutoCanvas's absolute bridge state directory.")
        self.credentials = Path(directory) / "bridge-credentials.json"
        port = os.environ.get("CANVAS_BRIDGE_PORT", "47821").strip()
        if not port.isascii() or not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
            raise CanvasAPIError("CANVAS_BRIDGE_PORT must be between 1 and 65535.")
        self.endpoint = f"http://127.0.0.1:{int(port)}/request"

    def _client_key(self) -> str:
        try:
            with self.credentials.open("rb") as file:
                state = json.loads(file.read(4097))
        except (OSError, ValueError) as exc:
            raise CanvasAPIError("Start the AutoCanvas bridge and check its state directory.") from exc
        if not isinstance(state, dict) or state.get("protocolVersion") != 1 or state.get("origin") != self.origin:
            raise CanvasAPIError("The AutoCanvas bridge state must match the configured Canvas origin and protocol version 1.")
        key = state.get("clientSecret")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
            raise CanvasAPIError("The AutoCanvas bridge state has an invalid local client key.")
        return key

    def request(self, operation: dict) -> dict:
        with requests.Session() as http:
            http.trust_env = False
            try:
                with http.post(
                    self.endpoint,
                    json=operation,
                    headers={"X-Canvas-Bridge-Key": self._client_key()},
                    allow_redirects=False,
                    timeout=(3, 35),
                    stream=True,
                ) as response:
                    body = bytearray()
                    for chunk in response.iter_content(65536):
                        body.extend(chunk)
                        if len(body) > 12 * 1024 * 1024:
                            raise CanvasAPIError("The Canvas bridge response exceeded 12 MiB.")
                    status = response.status_code
                result = json.loads(body)
            except requests.RequestException as exc:
                raise CanvasAPIError("Could not reach the local AutoCanvas bridge. Start it and retry.") from exc
            except ValueError as exc:
                raise CanvasAPIError("The AutoCanvas bridge returned an invalid response.") from exc
        if status != 200:
            error = result.get("error") if isinstance(result, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            message = {
                "canvas_not_open": "Open the configured Canvas site in the paired Chrome profile.",
                "extension_disconnected": "Reconnect the AutoCanvas extension in Chrome.",
                "canvas_authentication_required": "Sign in to Canvas in the paired Chrome profile.",
                "canvas_permission_denied": "Chrome or Canvas denied access. Check the extension's site access and your Canvas permissions.",
                "invalid_request": "This Canvas operation is outside the Chrome bridge's read-only API allowlist.",
            }.get(code, f"The local AutoCanvas bridge returned HTTP {status}.")
            raise CanvasAPIError(message, status_code=status)
        if not isinstance(result, dict) or type(result.get("status")) is not int or "body" not in result:
            raise CanvasAPIError("The AutoCanvas bridge returned an invalid Canvas response.")
        return result

    def check(self) -> None:
        result = self.request({"type": "session-health"})
        body = result["body"]
        if result["status"] != 200 or not isinstance(body, dict) or not body.get("id"):
            raise CanvasAPIError("Sign in to Canvas in the paired Chrome profile.", status_code=401)


class ChromeBridgeSession(requests.Session):
    """Present Canvas JSON and pagination headers to canvasapi's existing requester."""

    def __init__(self, bridge: ChromeBridge) -> None:
        super().__init__()
        self.trust_env = False
        self.bridge = bridge

    def send(self, request: requests.PreparedRequest, **kwargs) -> requests.Response:
        url = urlsplit(request.url or "")
        if (
            request.method != "GET" or request.body is not None or url.fragment
            or f"{url.scheme}://{url.netloc}" != self.bridge.origin
            or not url.path.startswith("/api/v1/")
        ):
            raise CanvasAPIError("Chrome bridge mode supports read-only requests to the configured Canvas API.")
        params = parse_qsl(url.query, keep_blank_values=True)
        # canvasapi can send its pagination default alongside the caller's identical limit.
        page_sizes = [value for key, value in params if key == "per_page"]
        if len(page_sizes) > 1 and len(set(page_sizes)) == 1:
            params = [(key, value) for key, value in params if key != "per_page"]
            params.append(("per_page", page_sizes[0]))
        path = url.path + (f"?{urlencode(params)}" if params else "")
        result = self.bridge.request({"type": "canvas-get", "path": path})
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = result["status"]
        response.encoding = "utf-8"
        if 300 <= response.status_code < 400:
            raise CanvasAPIError("Canvas redirected the request. Check your Chrome session and Canvas address.")
        response._content = json.dumps(result["body"], ensure_ascii=False).encode("utf-8")
        response._content_consumed = True
        response.headers["Content-Type"] = result.get("contentType") or "application/json"
        if isinstance(result.get("link"), str):
            response.headers["Link"] = result["link"]
        return response
