"""Local transport for Canvas MCP's Chrome extension."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

import requests
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from .errors import CanvasAPIError

PORT = 47937
BRIDGE_URL = f"ws://127.0.0.1:{PORT}"
MAX_RESPONSE = 12 * 1024 * 1024


def state_path() -> Path:
    override = os.getenv("CANVAS_CHROME_STATE_DIR")
    if override:
        return Path(override).expanduser().resolve() / "chrome.json"
    if os.name == "nt":
        root = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / "canvasmcp" / "chrome.json"


def validate_origin(value: str) -> str:
    value = value.strip().rstrip("/")
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise CanvasAPIError("Enter the HTTPS origin of your Canvas site.") from exc
    if (
        url.scheme != "https" or not url.hostname or url.username is not None
        or url.password is not None or url.path or url.query or url.fragment
        or not re.fullmatch(r"https://[^/\s?#\\]+", value)
    ):
        raise CanvasAPIError("Enter the HTTPS origin of your Canvas site.")
    return f"https://{url.hostname.lower()}" + (f":{port}" if port not in (None, 443) else "")


@dataclass(frozen=True, slots=True)
class ChromeSettings:
    origin: str
    key: str

    @classmethod
    def load(cls) -> ChromeSettings:
        try:
            raw = json.loads(state_path().read_text(encoding="utf-8"))
            origin = validate_origin(raw["origin"])
            key = raw["key"]
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
                raise ValueError("invalid key")
        except (OSError, TypeError, KeyError, ValueError) as exc:
            raise CanvasAPIError("Run canvas chrome-setup to configure Chrome.") from exc
        return cls(origin, key)

    @classmethod
    def create(cls, origin: str) -> ChromeSettings:
        path = state_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
                json.dump({"origin": origin, "key": secrets.token_urlsafe(32)}, file)
        except FileExistsError:
            pass
        settings = cls.load()
        if settings.origin != origin:
            raise CanvasAPIError(f"Chrome is already configured for {settings.origin}.")
        return settings

    def proof(self, purpose: str) -> str:
        return hmac.new(self.key.encode(), purpose.encode(), hashlib.sha256).hexdigest()

    def pairing_code(self, window: int | None = None) -> str:
        window = int(time.time()) // 300 if window is None else window
        return self.proof(f"pair:{window}")[:16]


def chrome_bridge_enabled() -> bool:
    if any(os.getenv(name) for name in ("CANVAS_SESSION_COOKIE", "CANVAS_CSRF_TOKEN")):
        return False
    if os.getenv("CANVAS_COOKIE_BROWSER", "chrome").strip().lower() != "chrome":
        return False
    return state_path().is_file()


def chrome_bridge_origin() -> str:
    origin = ChromeSettings.load().origin
    configured = os.getenv("CANVAS_BASE_URL")
    if configured and validate_origin(configured) != origin:
        raise CanvasAPIError("CANVAS_BASE_URL differs from the site paired with Chrome.")
    return origin


class ChromeBridge:
    def __init__(self, origin: str) -> None:
        self.origin = origin
        self.settings = ChromeSettings.load()
        if self.settings.origin != origin:
            raise CanvasAPIError("The configured Chrome tab has a different Canvas origin.")

    def _call(self, operation: dict, *, open_timeout: float = 1) -> dict:
        with connect(
            BRIDGE_URL, proxy=None, open_timeout=open_timeout, close_timeout=1,
            max_size=MAX_RESPONSE, compression=None,
        ) as socket:
            socket.send(json.dumps({"role": "client", "key": self.settings.key, **operation}))
            result = json.loads(socket.recv(timeout=23))
        if not isinstance(result, dict):
            raise CanvasAPIError("The local Chrome connection returned an invalid response.")
        if "error" in result:
            raise CanvasAPIError(result["error"], status_code=result.get("status"))
        return result

    def start(self) -> None:
        try:
            self._call({"operation": "status"})
            return
        except OSError:
            pass
        except (WebSocketException, ValueError) as exc:
            raise CanvasAPIError(f"The Canvas MCP Chrome port {PORT} is in use.") from exc

        options = (
            {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
            if os.name == "nt" else {"start_new_session": True}
        )
        subprocess.Popen(
            [sys.executable, "-m", "auth.chrome_daemon"], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options,
        )
        for _ in range(25):
            try:
                self._call({"operation": "status"})
                return
            except (OSError, WebSocketException):
                time.sleep(0.2)
        raise CanvasAPIError("The local Canvas MCP Chrome connection could not start.")

    def request(self, operation: dict) -> dict:
        try:
            return self._call(operation)
        except (ConnectionRefusedError, TimeoutError):
            self.start()
            try:
                return self._call(operation)
            except (OSError, WebSocketException, ValueError) as exc:
                raise CanvasAPIError("Reconnect the Canvas MCP extension in Chrome and retry.") from exc
        except (OSError, WebSocketException, ValueError) as exc:
            raise CanvasAPIError("Reconnect the Canvas MCP extension in Chrome and retry.") from exc

    def check(self) -> None:
        self.start()
        result = self.request({"operation": "get", "path": "/api/v1/users/self/profile"})
        body = result.get("body")
        if result.get("status") != 200 or not isinstance(body, dict) or not body.get("id"):
            raise CanvasAPIError("Sign in to Canvas in the paired Chrome profile.", status_code=401)


class ChromeBridgeSession(requests.Session):
    """Present Canvas JSON and pagination headers to the existing requester."""

    def __init__(self, bridge: ChromeBridge) -> None:
        super().__init__()
        self.trust_env = False
        self.bridge = bridge

    def send(self, request: requests.PreparedRequest, **kwargs) -> requests.Response:
        url = urlsplit(request.url or "")
        if (
            request.method != "GET" or request.body is not None or url.fragment
            or f"{url.scheme}://{url.netloc}" != self.bridge.origin
        ):
            raise CanvasAPIError("The Chrome extension accepts read-only requests to your Canvas site.")
        params = parse_qsl(url.query, keep_blank_values=True)
        # canvasapi can append its page size alongside the caller's identical value.
        page_sizes = [value for key, value in params if key == "per_page"]
        if len(page_sizes) > 1 and len(set(page_sizes)) == 1:
            params = [(key, value) for key, value in params if key != "per_page"]
            params.append(("per_page", page_sizes[0]))
        path = url.path + (f"?{urlencode(params)}" if params else "")
        result = self.bridge.request({"operation": "get", "path": path})
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = result["status"]
        response.encoding = "utf-8"
        response._content = json.dumps(result["body"], ensure_ascii=False).encode("utf-8")
        response._content_consumed = True
        response.headers["Content-Type"] = "application/json"
        if isinstance(result.get("link"), str):
            response.headers["Link"] = result["link"]
        return response
