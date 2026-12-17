"""Unit tests for mock_server.server using FastAPI TestClient."""

import pytest
from fastapi.testclient import TestClient

from mock_server.server import app

AUTH_HEADERS = {"Authorization": "Bearer test-token"}


@pytest.fixture(autouse=True)
def reset_server() -> None:
    spec = {
        "app_name": "MockTestApp",
        "base_url": "http://localhost:8001",
        "auth": {"type": "bearer_token", "header": "Authorization"},
        "endpoints": {
            "current_user": {"method": "GET", "path": "/users/me", "response_items_key": None},
            "list_users": {"method": "GET", "path": "/organization_memberships", "response_items_key": "collection"},
            "list_usage": {"method": "GET", "path": "/scheduled_events", "response_items_key": "collection"},
        },
        "pagination": {
            "style": "page_token",
            "param_names": {"token": "page_token", "limit": "count"},
            "next_token_path": "pagination.next_page_token",
        },
    }
    with TestClient(app) as client:
        client.post("/__configure", json=spec)
        client.post("/__reset")


def test_requires_bearer_token() -> None:
    client = TestClient(app)
    assert client.get("/users/me").status_code == 401
    assert client.get("/organization_memberships").status_code == 401
    assert client.get("/scheduled_events").status_code == 401


def test_paginates_25_users_and_60_events_ending_with_null_token() -> None:
    client = TestClient(app)

    users = []
    token = None
    while True:
        params = {"count": 10}
        if token is not None:
            params["page_token"] = token
        resp = client.get("/organization_memberships", headers=AUTH_HEADERS, params=params)
        assert resp.status_code == 200
        body = resp.json()
        users.extend(body["collection"])
        token = body["pagination"]["next_page_token"]
        if token is None:
            break
    assert len(users) == 25

    events = []
    token = None
    while True:
        params = {"count": 25}
        if token is not None:
            params["page_token"] = token
        resp = client.get("/scheduled_events", headers=AUTH_HEADERS, params=params)
        assert resp.status_code == 200
        body = resp.json()
        events.extend(body["collection"])
        token = body["pagination"]["next_page_token"]
        if token is None:
            break
    assert len(events) == 60


def test_rate_limit_and_server_error_modes_with_reset_and_request_log() -> None:
    client = TestClient(app)

    rl_headers = {**AUTH_HEADERS, "X-Mock-Mode": "rate_limit"}
    r1 = client.get("/organization_memberships", headers=rl_headers)
    r2 = client.get("/organization_memberships", headers=rl_headers)
    r3 = client.get("/organization_memberships", headers=rl_headers)
    assert r1.status_code == 429 and r1.headers.get("Retry-After") == "1"
    assert r2.status_code == 429 and r2.headers.get("Retry-After") == "1"
    assert r3.status_code == 200

    se_headers = {**AUTH_HEADERS, "X-Mock-Mode": "server_error"}
    s1 = client.get("/scheduled_events", headers=se_headers)
    s2 = client.get("/scheduled_events", headers=se_headers)
    assert s1.status_code == 500
    assert s2.status_code == 200

    reqs = client.get("/__requests").json()["requests"]
    assert len(reqs) == 5
    assert all(req["method"] == "GET" for req in reqs)

    assert client.post("/__reset").status_code == 200
    assert client.get("/__requests").json()["requests"] == []
    # Counter reset: rate_limit returns 429 again on first call
    assert client.get("/organization_memberships", headers=rl_headers).status_code == 429
