from __future__ import annotations

import os

from auth.bridge import ChromeBridge, chrome_bridge_enabled, chrome_bridge_origin
from auth.errors import (
    CanvasAPIError,
    missing_chrome_session_error,
)
from auth.probe import get_auth_status as get_cookie_auth_status
from auth.session import (
    apply_chrome_session_to_http_session,
    cookie_browser,
    read_chrome_session_cookies,
    resolve_canvas_base_url,
)


def ensure_canvas_auth_configured() -> str:
    if chrome_bridge_enabled():
        ChromeBridge(chrome_bridge_origin()).check()
        return "chrome-session"
    base_url = resolve_canvas_base_url()
    if read_chrome_session_cookies(base_url):
        if os.getenv("CANVAS_SESSION_COOKIE") and os.getenv("CANVAS_CSRF_TOKEN"):
            return "cookie-env"
        return f"{cookie_browser()}-session"
    raise missing_chrome_session_error(base_url)


def get_auth_status(**kwargs):
    if not chrome_bridge_enabled():
        return get_cookie_auth_status(**kwargs)
    try:
        origin = chrome_bridge_origin()
        ChromeBridge(origin).check()
    except CanvasAPIError as exc:
        return {"auth_mode": "chrome-session", "auth_verified": False, "auth_status": "error", "error": str(exc)}
    return {
        "auth_mode": "chrome-session",
        "auth_verified": True,
        "auth_status": "verified",
        "resolved_canvas_base_url": origin,
    }


__all__ = [
    "apply_chrome_session_to_http_session",
    "CanvasAPIError",
    "ensure_canvas_auth_configured",
    "get_auth_status",
    "missing_chrome_session_error",
    "read_chrome_session_cookies",
    "resolve_canvas_base_url",
]
