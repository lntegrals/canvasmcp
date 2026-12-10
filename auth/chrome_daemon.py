"""Loopback broker between normal Canvas MCP clients and the bundled extension."""

from __future__ import annotations

from concurrent.futures import Future
import hmac
import json
import re
from threading import Lock
import time
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve

from .bridge import ChromeSettings, MAX_RESPONSE, PORT

EXTENSION = re.compile(r"chrome-extension://[a-p]{32}")
CANVAS_ID = r"[1-9]\d*(?:~[1-9]\d*)?"
COURSE = rf"/api/v1/courses/{CANVAS_ID}"
PATHS = tuple(re.compile(pattern) for pattern in (
    r"/api/v1/(?:courses|announcements|planner/items|planner/overrides|conversations)",
    r"/api/v1/users/self/(?:profile|todo|favorites/courses)",
    rf"/api/v1/conversations/{CANVAS_ID}",
    rf"/api/v1/files/{CANVAS_ID}",
    COURSE,
    rf"{COURSE}/(?:assignments|assignment_groups|modules|files|folders|discussion_topics|quizzes)(?:/{CANVAS_ID})?",
    rf"{COURSE}/(?:front_page|tabs|users|todo|enrollments|students/submissions)",
    rf"{COURSE}/pages(?:/(?:page_id:{CANVAS_ID}|[\w-]+))?",
    rf"{COURSE}/modules/{CANVAS_ID}/items(?:/{CANVAS_ID})?",
    rf"{COURSE}/assignments/{CANVAS_ID}/submissions/(?:self|{CANVAS_ID})",
    rf"{COURSE}/discussion_topics/{CANVAS_ID}/view",
))


def allowed_path(path: object) -> bool:
    if (
        not isinstance(path, str) or len(path) > 8192 or not path.startswith("/api/v1/")
        or re.search(r"[\\#\s\x00-\x1f\x7f]", path)
    ):
        return False
    url = urlsplit(path)
    if re.search(r"%(?:2e|2f|5c|25|00)", url.path, re.IGNORECASE):
        return False
    decoded = unquote(url.path)
    if not any(pattern.fullmatch(decoded) for pattern in PATHS):
        return False
    params = parse_qs(url.query, keep_blank_values=True)
    if {"access_token", "authenticity_token", "verifier", "_method"} & {key.lower() for key in params}:
        return False
    # Reading a conversation normally marks it read in Canvas.
    if decoded.startswith("/api/v1/conversations/"):
        return params.get("auto_mark_as_read") == ["false"]
    return True


class Broker:
    def __init__(self, settings: ChromeSettings) -> None:
        self.settings = settings
        self.lock = Lock()
        self.extension = None
        self.pending: dict[str, Future] = {}
        self.last_pair = 0.0

    @staticmethod
    def send(socket, message: dict) -> None:
        socket.send(json.dumps(message, ensure_ascii=False))

    def handle(self, socket) -> None:
        try:
            packet = json.loads(socket.recv(timeout=4))
            if not isinstance(packet, dict):
                return
            origin = socket.request.headers.get("Origin")
            role = packet.get("role")
            key = packet.get("key")
            if role == "client" and origin is None and isinstance(key, str) and hmac.compare_digest(key, self.settings.key):
                self.client(socket, packet)
            elif origin and EXTENSION.fullmatch(origin) and packet.get("origin") == self.settings.origin:
                if role == "pair":
                    self.pair(socket, key)
                elif (
                    role == "extension" and isinstance(key, str)
                    and hmac.compare_digest(key, self.settings.proof("extension"))
                ):
                    self.browser(socket)
                else:
                    self.send(socket, {"error": "Pair Canvas MCP in the extension options."})
            else:
                self.send(socket, {"error": "The Canvas MCP connection was not authorized."})
        except (ConnectionClosed, TimeoutError, ValueError, TypeError):
            return

    def pair(self, socket, key: str) -> None:
        with self.lock:
            now = time.monotonic()
            permitted = now - self.last_pair >= 1
            self.last_pair = now
        current = int(time.time()) // 300
        if not permitted or not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{16}", key) or not any(
            hmac.compare_digest(key, self.settings.pairing_code(window)) for window in (current, current - 1)
        ):
            self.send(socket, {"error": "Pairing code rejected. Run canvas chrome-setup for a fresh code."})
            return
        self.send(socket, {"key": self.settings.proof("extension")})

    def browser(self, socket) -> None:
        self.send(socket, {"connected": True})
        with self.lock:
            previous = self.extension
            self.extension = socket
        if previous is not None:
            previous.close()
        try:
            for raw in socket:
                message = json.loads(raw)
                if not isinstance(message, dict) or not isinstance(message.get("id"), str):
                    continue
                with self.lock:
                    future = self.pending.get(message["id"])
                    if self.extension is socket and future is not None and not future.done():
                        future.set_result(message)
        finally:
            with self.lock:
                if self.extension is socket:
                    self.extension = None

    def client(self, socket, packet: dict) -> None:
        operation = packet.get("operation")
        if operation == "status":
            self.send(socket, {"connected": self.extension is not None})
            return
        if operation != "get" or not allowed_path(packet.get("path")):
            self.send(socket, {"error": "Canvas MCP's Chrome extension does not support this request."})
            return

        request_id = uuid4().hex
        future = Future()
        with self.lock:
            browser = self.extension
            if browser is not None:
                self.pending[request_id] = future
        if browser is None:
            self.send(socket, {"error": "Install or reconnect the Canvas MCP extension in Chrome."})
            return
        try:
            self.send(browser, {"id": request_id, "path": packet["path"]})
            result = future.result(timeout=20)
            if "error" in result:
                payload = {"error": str(result["error"])[:300]}
            elif type(result.get("status")) is int and 200 <= result["status"] <= 599 and "body" in result:
                payload = {"status": result["status"], "body": result["body"]}
                if isinstance(result.get("link"), str) and len(result["link"]) < 65536:
                    payload["link"] = result["link"]
            else:
                payload = {"error": "Chrome returned an invalid Canvas response."}
        except (ConnectionClosed, TimeoutError):
            payload = {"error": "Chrome did not answer. Keep a signed-in Canvas tab open and retry."}
        finally:
            with self.lock:
                self.pending.pop(request_id, None)
        self.send(socket, payload)


def main() -> None:
    broker = Broker(ChromeSettings.load())
    with serve(
        broker.handle, "127.0.0.1", PORT, origins=[None, EXTENSION],
        max_size=MAX_RESPONSE, compression=None, open_timeout=3, close_timeout=1,
    ) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
