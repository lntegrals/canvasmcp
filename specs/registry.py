from __future__ import annotations

from dataclasses import replace

from jsonschema import Draft202012Validator

from auth import CanvasAPIError
from auth.bridge import chrome_bridge_enabled
from specs.assignments import ASSIGNMENT_TOOL_SPECS
from specs.content import CONTENT_TOOL_SPECS
from specs.core import CORE_TOOL_SPECS
from specs.courses import COURSE_TOOL_SPECS
from specs.inbox import INBOX_TOOL_SPECS
from specs.planner import PLANNER_TOOL_SPECS
from specs.quizzes import QUIZ_TOOL_SPECS
from specs.schema import ToolSpec
from tools.common import canvas_api_tool_error, missing_argument, tool_error

TOOL_SPECS: list[ToolSpec] = [
    *CORE_TOOL_SPECS,
    *COURSE_TOOL_SPECS,
    *ASSIGNMENT_TOOL_SPECS,
    *CONTENT_TOOL_SPECS,
    *INBOX_TOOL_SPECS,
    *QUIZ_TOOL_SPECS,
    *PLANNER_TOOL_SPECS,
]

_SPEC_MAP: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}

# The bridge supports a subset of the legacy Canvas API paths and query parameters.
_CHROME_BRIDGE_TOOLS = {
    "get_today": (),
    "list_courses": (),
    "resolve_course": (),
    "get_course_overview": (),
    "get_course_syllabus": (),
    "list_course_pages": ("search", "published_only"),
    "canvas_get_page": (),
    "list_modules": ("search",),
    "list_course_assignments": ("search", "bucket"),
    "get_assignment_details": (),
    "get_assignment_rubric": ("include_assessment", "include_peer_reviews"),
    "list_assignment_groups": (),
    "list_course_files": ("search", "sort", "order"),
    "list_todo_items": (),
    "list_planner_items": ("incomplete_only",),
}


def available_tool_specs() -> list[ToolSpec]:
    if not chrome_bridge_enabled():
        return TOOL_SPECS
    return [
        replace(spec, parameters={
            **spec.parameters,
            "properties": {
                key: value for key, value in spec.parameters["properties"].items()
                if key not in _CHROME_BRIDGE_TOOLS[spec.name]
            },
        })
        for spec in TOOL_SPECS if spec.name in _CHROME_BRIDGE_TOOLS
    ]

# A blank query returns no matches by design, so it skips the blank check below.
_BLANK_ALLOWED = {("resolve_course", "query")}


def _is_blank(value: object) -> bool:
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return not any(str(item).strip() for item in value)
    return False


def dispatch_tool_call(
    name: str, args: dict[str, object] | None = None
) -> dict[str, object]:
    spec = _SPEC_MAP.get(name)
    if spec is None:
        return tool_error("unknown_tool", f"Unknown tool: {name}")
    if chrome_bridge_enabled():
        excluded = _CHROME_BRIDGE_TOOLS.get(name)
        if excluded is None:
            return tool_error("unsupported_in_chrome_bridge", f"{name} is unavailable in Chrome bridge mode.")
        supplied = args or {}
        used = [
            key for key in excluded
            if supplied.get(key) not in (None, "")
            and (supplied[key] is not False or key == "published_only")
        ]
        if used:
            return tool_error("unsupported_in_chrome_bridge", f"Chrome bridge mode does not support: {', '.join(used)}.")

    payload = {
        key: value
        for key, value in (args or {}).items()
        if value is not None or key not in spec.parameters["properties"]
    }
    error = next(Draft202012Validator(spec.parameters).iter_errors(payload), None)
    if error is not None:
        path = ".".join(map(str, error.absolute_path))
        message = f"{path}: {error.message}" if path else error.message
        code = (
            "missing_argument" if error.validator == "required" else "invalid_argument"
        )
        return tool_error(code, message)

    # The schema accepts "" and [], so blank required values are rejected here.
    for key in spec.parameters.get("required", []):
        if (name, key) not in _BLANK_ALLOWED and _is_blank(payload[key]):
            return missing_argument(key)

    try:
        return spec.handler(payload)
    except CanvasAPIError as exc:
        return canvas_api_tool_error(exc)
    except Exception as exc:
        return tool_error("internal_error", str(exc))
