from contextlib import contextmanager
import json
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from websockets.sync.client import connect
from websockets.sync.server import serve

import auth.bridge as chrome
from auth.bridge import ChromeBridge, ChromeBridgeSession, ChromeSettings
from auth.chrome_daemon import Broker, EXTENSION, allowed_path
from auth.errors import CanvasAPIError
from client import CanvasClient
from specs.registry import available_tool_specs, dispatch_tool_call

ORIGIN = "https://canvas.example.test"
EXTENSION_ORIGIN = "chrome-extension://" + "a" * 32


class StubBridge:
    origin = ORIGIN

    def __init__(self):
        self.requests = []

    def request(self, operation):
        self.requests.append(operation)
        query = parse_qs(urlsplit(operation["path"]).query)
        if query.get("page") == ["2"]:
            return {"status": 200, "body": [{"id": 2}]}
        assert query["per_page"] == ["100"]
        return {
            "status": 200,
            "body": [{"id": 1}],
            "link": f'<{self.origin}/api/v1/users/self/favorites/courses?page=2&per_page=100>; rel="next"',
        }


def test_chrome_favorites_follow_canvas_pagination():
    bridge = StubBridge()
    client = CanvasClient(base_url=bridge.origin, chrome_bridge=bridge)
    assert [course["id"] for course in client.list_courses(limit=2)] == [1, 2]
    assert len(bridge.requests) == 2


@pytest.mark.parametrize(("method", "url"), [
    ("POST", ORIGIN + "/api/v1/courses"),
    ("GET", "https://other.example.test/api/v1/courses"),
])
def test_chrome_session_rejects_requests_outside_its_scope(method, url):
    bridge = StubBridge()
    with ChromeBridgeSession(bridge) as session, pytest.raises(CanvasAPIError):
        session.request(method, url)
    assert not bridge.requests


@pytest.mark.parametrize("path", [
    "/api/v1/courses/42/assignments/%2e%2e",
    "/api/v1/courses/42?access_token=secret",
    "/api/v1/conversations/42",
    "/api/v1/conversations/42?auto_mark_as_read=true",
    "https://canvas.example.test/api/v1/courses",
])
def test_broker_rejects_unapproved_paths(path):
    assert not allowed_path(path)


@pytest.fixture
def settings(monkeypatch, tmp_path):
    monkeypatch.setenv("CANVAS_CHROME_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("CANVAS_COOKIE_BROWSER", raising=False)
    monkeypatch.delenv("CANVAS_SESSION_COOKIE", raising=False)
    monkeypatch.delenv("CANVAS_CSRF_TOKEN", raising=False)
    return ChromeSettings.create(ORIGIN)


def test_paired_installation_selects_chrome_without_an_auth_flag(settings):
    tools = {spec.name: spec for spec in available_tool_specs()}
    assert "list_announcements" in tools and "get_inbox_conversation" in tools
    assert all(spec.read_only for spec in tools.values())
    assert "bucket" in tools["list_course_assignments"].parameters["properties"]
    result = dispatch_tool_call("create_todo_note")
    assert result["error"] == "unsupported_in_chrome"


@contextmanager
def broker_endpoint(settings, monkeypatch):
    broker = Broker(settings)
    with serve(broker.handle, "127.0.0.1", 0, origins=[None, EXTENSION]) as server:
        port = server.socket.getsockname()[1]
        endpoint = f"ws://127.0.0.1:{port}"
        monkeypatch.setattr(chrome, "BRIDGE_URL", endpoint)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield endpoint
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_pair_and_read_through_real_broker(settings, monkeypatch):
    with broker_endpoint(settings, monkeypatch) as endpoint:
        with connect(endpoint, origin=EXTENSION_ORIGIN, proxy=None) as pair:
            pair.send(json.dumps({"role": "pair", "origin": ORIGIN, "key": settings.pairing_code()}))
            key = json.loads(pair.recv(timeout=3))["key"]
        with connect(endpoint, origin=EXTENSION_ORIGIN, proxy=None) as extension:
            extension.send(json.dumps({"role": "extension", "origin": ORIGIN, "key": key}))
            assert json.loads(extension.recv(timeout=3))["connected"]

            def reply():
                request = json.loads(extension.recv(timeout=3))
                assert request["path"] == "/api/v1/users/self/profile"
                extension.send(json.dumps({"id": request["id"], "status": 200, "body": {"id": "42"}}))

            thread = Thread(target=reply, daemon=True)
            thread.start()
            ChromeBridge(ORIGIN).check()
            thread.join(timeout=3)
            assert not thread.is_alive()
