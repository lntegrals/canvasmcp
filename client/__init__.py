from __future__ import annotations

from auth import (
    missing_chrome_session_error,
    read_chrome_session_cookies,
    resolve_canvas_base_url,
)
from auth.bridge import ChromeBridge, chrome_bridge_enabled, chrome_bridge_origin

from .assignments import CanvasAssignmentsMixin
from .base import CanvasClientBase
from .content import CanvasContentMixin
from .courses import CanvasCoursesMixin
from .inbox import CanvasInboxMixin
from .planner import CanvasPlannerMixin
from .quizzes import CanvasQuizzesMixin
from .submissions_write import CanvasSubmissionsWriteMixin


class CanvasClient(
    CanvasCoursesMixin,
    CanvasAssignmentsMixin,
    CanvasSubmissionsWriteMixin,
    CanvasContentMixin,
    CanvasInboxMixin,
    CanvasQuizzesMixin,
    CanvasPlannerMixin,
    CanvasClientBase,
):
    pass


def create_canvas_client_from_env() -> CanvasClient:
    if chrome_bridge_enabled():
        origin = chrome_bridge_origin()
        return CanvasClient(base_url=origin, chrome_bridge=ChromeBridge(origin))
    base_url = resolve_canvas_base_url()
    cookies = read_chrome_session_cookies(base_url)
    if cookies:
        return CanvasClient(
            base_url=base_url,
            cookie_provider=lambda: read_chrome_session_cookies(base_url),
        )
    raise missing_chrome_session_error(base_url)
