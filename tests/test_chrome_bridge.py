from urllib.parse import parse_qs, urlsplit

import pytest

from auth.bridge import ChromeBridgeSession
from auth.errors import CanvasAPIError
from client import CanvasClient
from specs.registry import available_tool_specs, dispatch_tool_call


class StubBridge:
    origin = "https://canvas.example.test"

    def __init__(self):
        self.requests = []

    def request(self, operation):
        self.requests.append(operation)
        query = parse_qs(urlsplit(operation["path"]).query)
        if query.get("page") == ["2"]:
            return {"status": 200, "body": [{"id": 2, "is_favorite": True}]}
        assert query["per_page"] == ["100"]
        return {
            "status": 200,
            "body": [{"id": 1, "is_favorite": False}],
            "link": f'<{self.origin}/api/v1/courses?page=2&per_page=100>; rel="next"',
        }


def test_chrome_favorites_follow_canvas_pagination():
    bridge = StubBridge()
    client = CanvasClient(base_url=bridge.origin, chrome_bridge=bridge)
    assert [course["id"] for course in client.list_courses(limit=1)] == [2]
    assert len(bridge.requests) == 2


@pytest.mark.parametrize(("method", "url"), [
    ("POST", "https://canvas.example.test/api/v1/courses"),
    ("GET", "https://other.example.test/api/v1/courses"),
    ("GET", "https://canvas.example.test/login"),
])
def test_chrome_session_rejects_requests_outside_its_scope(method, url):
    bridge = StubBridge()
    with ChromeBridgeSession(bridge) as session, pytest.raises(CanvasAPIError):
        session.request(method, url)
    assert not bridge.requests


def test_chrome_tool_catalog_is_read_only(monkeypatch):
    monkeypatch.setenv("CANVAS_AUTH_MODE", "chrome-bridge")
    specs = {spec.name: spec for spec in available_tool_specs()}
    assert "list_courses" in specs
    assert all(spec.read_only for spec in specs.values())
    assert "create_todo_note" not in specs
    assert "bucket" not in specs["list_course_assignments"].parameters["properties"]
    result = dispatch_tool_call("list_course_assignments", {"bucket": "upcoming"})
    assert result["error"] == "unsupported_in_chrome_bridge"
