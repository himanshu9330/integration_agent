"""Tests for all 5 pagination styles, 5 auth models, and normalization against spec-driven mock_server."""

import os
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mock_server.server import app
from templates.client_template import ApiClient, normalize_usage, normalize_user


def _patch_session_to_testclient(tc: TestClient):
    """Bridge requests.Session.get/post to FastAPI TestClient."""
    def _get(self, url, params=None, timeout=None):
        path = url.replace("http://localhost:8001", "")
        resp = tc.get(path, headers=dict(self.headers), params=params)
        fake = MagicMock()
        fake.status_code = resp.status_code
        fake.headers = resp.headers
        fake.json = resp.json
        if resp.status_code >= 400:
            fake.raise_for_status.side_effect = RuntimeError(f"HTTP {resp.status_code}")
        return fake

    def _post(self, url, data=None, timeout=None):
        path = url.replace("http://localhost:8001", "")
        resp = tc.post(path, headers=dict(self.headers), data=data)
        fake = MagicMock()
        fake.status_code = resp.status_code
        fake.headers = resp.headers
        fake.json = resp.json
        return fake

    return _get, _post


@pytest.mark.parametrize(
    "style,param_names,next_path",
    [
        ("page_token", {"token": "page_token", "limit": "count"}, "pagination.next_page_token"),
        ("cursor", {"cursor": "cursor", "limit": "limit"}, "meta.next_cursor"),
        ("offset", {"offset": "offset", "limit": "limit"}, None),
        ("page_number", {"page": "page", "limit": "per_page"}, None),
        ("link_header", {"limit": "per_page"}, None),
    ],
)
def test_all_five_pagination_styles(style: str, param_names: dict, next_path: str | None) -> None:
    spec = {
        "app_name": f"Pag_{style}",
        "base_url": "http://localhost:8001",
        "auth": {"type": "bearer_token", "header": "Authorization"},
        "endpoints": {
            "list_users": {"method": "GET", "path": "/users", "response_items_key": "items"},
            "list_usage": {"method": "GET", "path": "/events", "response_items_key": "items"},
        },
        "pagination": {
            "style": style,
            "param_names": param_names,
            "next_token_path": next_path,
        },
        "field_mapping": {
            "users": {"id": "id", "email": "email", "name": "name", "role": "role", "status": "status", "created_at": "created_at", "last_active_at": "last_active_at"},
            "usage": {"user_id": "user_id", "activity_type": "activity_type", "timestamp": "timestamp"},
        },
    }
    tc = TestClient(app)
    tc.post("/__configure", json=spec)
    tc.post("/__reset")

    get_fn, post_fn = _patch_session_to_testclient(tc)
    with patch("requests.Session.get", new=get_fn), patch("requests.Session.post", new=post_fn):
        client = ApiClient("http://localhost:8001", "test-token", spec=spec)
        users = client.get_users()
        usage = client.get_usage()

    assert len(users) == 25
    assert len(usage) == 60


@pytest.mark.parametrize(
    "auth_cfg,extra_env",
    [
        ({"type": "bearer_token", "header": "Authorization"}, {}),
        ({"type": "api_key_header", "header": "X-Custom-Key"}, {"API_KEY": "test-token"}),
        ({"type": "api_key_query", "query_param": "api_key"}, {"API_KEY": "test-token"}),
        ({"type": "basic"}, {"BASIC_USERNAME": "admin", "BASIC_PASSWORD": "test-token"}),
        ({"type": "oauth2", "token_url": "/oauth/token", "grant_type": "client_credentials"}, {"CLIENT_ID": "cid", "CLIENT_SECRET": "csec"}),
    ],
)
def test_all_five_auth_models(auth_cfg: dict, extra_env: dict) -> None:
    spec = {
        "app_name": f"Auth_{auth_cfg['type']}",
        "base_url": "http://localhost:8001",
        "auth": auth_cfg,
        "endpoints": {
            "list_users": {"method": "GET", "path": "/users", "response_items_key": "items"},
        },
        "pagination": {"style": "page_token", "param_names": {"token": "page_token", "limit": "count"}},
        "field_mapping": {"users": {"id": "id", "email": "email"}, "usage": {}},
    }
    tc = TestClient(app)
    tc.post("/__configure", json=spec)
    tc.post("/__reset")

    get_fn, post_fn = _patch_session_to_testclient(tc)
    with patch.dict(os.environ, extra_env, clear=False), \
         patch("requests.Session.get", new=get_fn), \
         patch("requests.Session.post", new=post_fn):
        client = ApiClient("http://localhost:8001", "test-token", spec=spec)
        users = client.get_users()

    assert len(users) == 25


def test_normalization_helpers_handle_nested_and_missing_fields() -> None:
    raw_user = {"uid": "u1", "profile": {"email": "a@b.com", "display_name": "Alice"}}
    mapping_u = {"id": "uid", "email": "profile.email", "name": "profile.display_name", "role": None, "status": "missing"}
    norm_u = normalize_user(raw_user, mapping_u)
    assert norm_u == {
        "id": "u1",
        "email": "a@b.com",
        "name": "Alice",
        "role": None,
        "status": None,
        "created_at": None,
        "last_active_at": None,
    }

    raw_usage = {"actor": {"id": "u1"}, "type": "login", "ts": "2026-01-01T00:00:00Z", "ip": "1.2.3.4"}
    mapping_e = {"user_id": "actor.id", "activity_type": "type", "timestamp": "ts"}
    norm_e = normalize_usage(raw_usage, mapping_e)
    assert norm_e["user_id"] == "u1"
    assert norm_e["activity_type"] == "login"
    assert norm_e["timestamp"] == "2026-01-01T00:00:00Z"
    assert norm_e["metadata"] == {"ip": "1.2.3.4"}
