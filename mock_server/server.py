"""Spec-driven FastAPI mock server for testing generated API integrations."""

import base64
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="Spec-Driven Mock API Server", version="2.0.0")

EXPECTED_TOKEN = "test-token"
OAUTH_ACCESS_TOKEN = "oauth-access-token"

_DEFAULT_SPEC: dict[str, Any] = {
    "app_name": "DefaultMockApp",
    "base_url": "http://localhost:8001",
    "auth": {"type": "bearer_token", "header": "Authorization"},
    "endpoints": {
        "current_user": {"method": "GET", "path": "/users/me", "response_items_key": None},
        "list_users": {"method": "GET", "path": "/users", "response_items_key": "collection"},
        "list_usage": {"method": "GET", "path": "/usage", "response_items_key": "collection"},
    },
    "pagination": {
        "style": "page_token",
        "param_names": {"token": "page_token", "limit": "count"},
        "next_token_path": "pagination.next_page_token",
        "max_page_size": 100,
    },
    "field_mapping": {
        "users": {
            "id": "id",
            "email": "email",
            "name": "name",
            "role": "role",
            "status": "status",
            "created_at": "created_at",
            "last_active_at": "last_active_at",
        },
        "usage": {
            "user_id": "user_id",
            "activity_type": "activity_type",
            "timestamp": "timestamp",
        },
    },
}

_active_spec: dict[str, Any] = dict(_DEFAULT_SPEC)
_mode_counters: dict[tuple[str, str], int] = defaultdict(int)
_request_log: list[dict[str, str]] = []
_served_ids: dict[str, set[str]] = {"users": set(), "usage": set()}


def _set_nested(target: dict[str, Any], dot_path: str, value: Any) -> None:
    """Set a value inside nested dicts using a dot-separated path."""
    if not dot_path:
        return
    parts = dot_path.split(".")
    curr = target
    for part in parts[:-1]:
        if part not in curr or not isinstance(curr[part], dict):
            curr[part] = {}
        curr = curr[part]
    curr[parts[-1]] = value


def _build_fake_users(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate 25 fake user records shaped according to spec.field_mapping.users."""
    mapping = (spec.get("field_mapping") or {}).get("users") or {}
    base_time = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    records: list[dict[str, Any]] = []
    for idx in range(1, 26):
        values = {
            "id": f"user-{idx:03d}",
            "email": f"user{idx}@example.com",
            "name": f"Test User {idx}",
            "role": "admin" if idx == 1 else "member",
            "status": "active",
            "created_at": (base_time + timedelta(days=idx)).isoformat(),
            "last_active_at": (base_time + timedelta(days=idx, hours=5)).isoformat(),
        }
        item: dict[str, Any] = {"id": values["id"]}
        for common_key, val in values.items():
            src_path = mapping.get(common_key)
            if src_path:
                _set_nested(item, src_path, val)
        records.append(item)
    return records


def _build_fake_usage(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate 60 fake usage records shaped according to spec.field_mapping.usage."""
    mapping = (spec.get("field_mapping") or {}).get("usage") or {}
    base_time = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
    records: list[dict[str, Any]] = []
    for idx in range(1, 61):
        host_idx = ((idx - 1) % 25) + 1
        values = {
            "user_id": f"user-{host_idx:03d}",
            "activity_type": "event" if idx % 2 == 0 else "api_call",
            "timestamp": (base_time + timedelta(hours=idx)).isoformat(),
        }
        item: dict[str, Any] = {"id": f"evt-{idx:03d}"}
        for common_key, val in values.items():
            src_path = mapping.get(common_key)
            if src_path:
                _set_nested(item, src_path, val)
        records.append(item)
    return records


@app.middleware("http")
async def record_requests(request: Request, call_next: Any) -> Any:
    """Record non-control API requests for sandbox verification."""
    if not request.url.path.startswith("/__"):
        _request_log.append({"method": request.method, "path": request.url.path})
    return await call_next(request)


def _check_auth(request: Request) -> JSONResponse | None:
    """Validate incoming request credentials according to active spec.auth."""
    auth_cfg = _active_spec.get("auth") or {"type": "bearer_token"}
    auth_type = (auth_cfg.get("type") or "bearer_token").lower()
    headers = {k.lower(): v for k, v in request.headers.items()}

    if auth_type in ("bearer_token", "oauth2"):
        header_name = (auth_cfg.get("header") or "Authorization").lower()
        val = headers.get(header_name, "")
        valid_tokens = {f"Bearer {EXPECTED_TOKEN}", f"Bearer {OAUTH_ACCESS_TOKEN}"}
        if val not in valid_tokens:
            return JSONResponse(status_code=401, content={"error": "Invalid or missing bearer token."})
        return None

    if auth_type in ("api_key_header", "api_key"):
        header_name = (auth_cfg.get("header") or "X-API-Key").lower()
        if headers.get(header_name) != EXPECTED_TOKEN:
            return JSONResponse(status_code=401, content={"error": f"Missing or invalid {header_name} header."})
        return None

    if auth_type == "api_key_query":
        param_name = auth_cfg.get("query_param") or "api_key"
        if request.query_params.get(param_name) != EXPECTED_TOKEN:
            return JSONResponse(status_code=401, content={"error": f"Missing or invalid {param_name} query param."})
        return None

    if auth_type == "basic":
        val = headers.get("authorization", "")
        if not val.startswith("Basic "):
            return JSONResponse(status_code=401, content={"error": "Missing Basic authorization."})
        try:
            decoded = base64.b64decode(val.split(" ", 1)[1]).decode("utf-8")
            if ":" not in decoded or EXPECTED_TOKEN not in decoded:
                return JSONResponse(status_code=401, content={"error": "Invalid Basic credentials."})
        except Exception:
            return JSONResponse(status_code=401, content={"error": "Malformed Basic credentials."})
        return None

    return None


def _check_mock_mode(path: str, mock_mode: str | None) -> JSONResponse | None:
    """Simulate rate_limit (429) or server_error (500) based on X-Mock-Mode."""
    if not mock_mode:
        return None
    mode = mock_mode.strip().lower()
    key = (mode, path)
    _mode_counters[key] += 1
    call_num = _mode_counters[key]

    if mode == "rate_limit" and call_num <= 2:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": "1", "X-RateLimit-Remaining": "0"},
            content={"error": "Rate limit exceeded."},
        )
    if mode == "server_error" and call_num == 1:
        return JSONResponse(
            status_code=500,
            content={"error": "Simulated server error."},
        )
    return None


def _paginate_response(
    request: Request,
    items: list[dict[str, Any]],
    items_key: str | None,
) -> JSONResponse:
    """Slice items and build paginated JSON + headers according to active spec.pagination."""
    pag = _active_spec.get("pagination") or {}
    style = (pag.get("style") or "page_token").lower()
    params_cfg = pag.get("param_names") or {}
    qp = request.query_params

    limit_param = (
        params_cfg.get("limit")
        or params_cfg.get("per_page")
        or params_cfg.get("count")
        or "count"
    )
    try:
        limit = max(1, min(100, int(qp.get(limit_param, 10))))
    except ValueError:
        limit = 10

    offset = 0
    if style == "offset":
        off_param = params_cfg.get("offset") or "offset"
        try:
            offset = max(0, int(qp.get(off_param, 0)))
        except ValueError:
            offset = 0
    elif style == "page_number":
        page_param = params_cfg.get("page") or "page"
        try:
            page_num = max(1, int(qp.get(page_param, 1)))
        except ValueError:
            page_num = 1
        offset = (page_num - 1) * limit
    else:
        tok_param = (
            params_cfg.get("token")
            or params_cfg.get("cursor")
            or ("page" if style == "link_header" else "page_token")
        )
        raw_tok = qp.get(tok_param)
        if raw_tok is not None:
            try:
                offset = max(0, int(raw_tok))
            except ValueError:
                offset = 0

    page = items[offset : offset + limit]
    next_offset = offset + limit
    has_more = next_offset < len(items)
    next_token = str(next_offset) if has_more else None

    headers: dict[str, str] = {"X-RateLimit-Limit": "100", "X-RateLimit-Remaining": "99"}
    if style == "link_header" and has_more:
        next_url = str(request.url.include_query_params(page=next_offset))
        headers["Link"] = f'<{next_url}>; rel="next"'

    if items_key is None:
        return JSONResponse(content=page, headers=headers)

    body: dict[str, Any] = {items_key: page}
    next_path = pag.get("next_token_path")
    if style in ("page_token", "cursor"):
        if next_path:
            _set_nested(body, next_path, next_token)
        else:
            key_name = "next_cursor" if style == "cursor" else "next_page_token"
            body["pagination"] = {"count": len(page), key_name: next_token}
    elif style == "offset":
        body["total"] = len(items)
        body["offset"] = offset
        body["limit"] = limit
    elif style == "page_number":
        body["page"] = (offset // limit) + 1
        body["total_pages"] = (len(items) + limit - 1) // limit

    return JSONResponse(content=body, headers=headers)


@app.post("/__configure")
def configure_mock(spec: dict[str, Any]) -> dict[str, str]:
    """Configure the mock server dynamically from an extracted Spec dictionary."""
    global _active_spec
    _active_spec = spec
    return {"status": "configured"}


@app.post("/__reset")
def reset_mock_state() -> dict[str, str]:
    """Reset in-memory mode counters, request logs, and served item counts."""
    _mode_counters.clear()
    _request_log.clear()
    _served_ids["users"].clear()
    _served_ids["usage"].clear()
    return {"status": "reset"}


@app.get("/__requests")
def get_request_log() -> dict[str, Any]:
    """Return recorded API requests and total unique items served per resource."""
    return {
        "requests": list(_request_log),
        "served": {
            "users": len(_served_ids["users"]),
            "usage": len(_served_ids["usage"]),
        },
    }


@app.get("/__stats")
def get_mock_stats() -> dict[str, Any]:
    """Return total served item counts and request log for sandbox verification."""
    return {
        "users_served": len(_served_ids["users"]),
        "usage_served": len(_served_ids["usage"]),
        "requests": list(_request_log),
    }


@app.post("/{full_path:path}")
async def handle_oauth_token(full_path: str) -> JSONResponse:
    """Serve OAuth2 token endpoint for client_credentials and refresh_token flows."""
    path = "/" + full_path.lstrip("/")
    auth_cfg = _active_spec.get("auth") or {}
    token_url = auth_cfg.get("token_url") or "/oauth/token"
    token_path = urlparse(token_url).path if "://" in token_url else token_url
    if path == token_path or path == "/oauth/token":
        return JSONResponse(
            content={
                "access_token": OAUTH_ACCESS_TOKEN,
                "refresh_token": "oauth-refresh-token",
                "token_type": "Bearer",
                "expires_in": 3600,
            }
        )
    return JSONResponse(status_code=405, content={"error": "POST only allowed on OAuth token endpoint."})


@app.get("/{full_path:path}")
async def handle_dynamic_get(
    full_path: str,
    request: Request,
    x_mock_mode: str | None = Header(default=None),
) -> JSONResponse:
    """Serve configured current_user, list_users, and list_usage GET endpoints."""
    path = "/" + full_path.lstrip("/")
    auth_err = _check_auth(request)
    if auth_err is not None:
        return auth_err

    mode_err = _check_mock_mode(path, x_mock_mode)
    if mode_err is not None:
        return mode_err

    endpoints = _active_spec.get("endpoints") or {}
    curr_ep = endpoints.get("current_user") or {}
    users_ep = endpoints.get("list_users") or {}
    usage_ep = endpoints.get("list_usage") or {}

    if curr_ep and path == curr_ep.get("path"):
        return JSONResponse(
            content={
                "id": "user-001",
                "email": "user1@example.com",
                "name": "Test User 1",
                "role": "admin",
                "status": "active",
            }
        )

    if users_ep and path == users_ep.get("path"):
        users = _build_fake_users(_active_spec)
        resp = _paginate_response(request, users, users_ep.get("response_items_key"))
        for u in users:
            _served_ids["users"].add(u["id"])
        return resp

    if usage_ep and path == usage_ep.get("path"):
        usage = _build_fake_usage(_active_spec)
        resp = _paginate_response(request, usage, usage_ep.get("response_items_key"))
        for e in usage:
            _served_ids["usage"].add(e["id"])
        return resp

    return JSONResponse(status_code=404, content={"error": f"Unknown endpoint path: {path}"})


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001)
