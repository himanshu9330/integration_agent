"""Unit tests for pipeline.ingest."""

import json
from unittest.mock import MagicMock, patch

import pytest

from pipeline.ingest import fetch_docs, load_openapi, trim_text


def test_fetch_docs_strips_scripts_styles_and_collapses_whitespace() -> None:
    html = (
        "<html><head><script>var secret = 1;</script><style>body{color:red;}</style></head>"
        "<body><nav>Home | Docs</nav><header>Header</header>"
        "<main><p>Authentication   uses    Bearer   tokens.  "
        + ("Rate limit details and pagination info. " * 20)
        + "</p></main><footer>Footer</footer></body></html>"
    )
    mock_resp = MagicMock(text=html, headers={"Content-Type": "text/html"})
    mock_resp.raise_for_status = MagicMock()

    with patch("pipeline.ingest.requests.get", return_value=mock_resp) as mock_get, \
         patch("pipeline.ingest._try_openapi_fallback", return_value=None):
        cleaned = fetch_docs("https://example.com/docs")

    mock_get.assert_called_once()
    assert "var secret" not in cleaned
    assert "color:red" not in cleaned
    assert "Home | Docs" not in cleaned
    assert "Footer" not in cleaned
    assert "   " not in cleaned
    assert len(cleaned) >= 500


def test_fetch_docs_under_500_chars_raises_clear_error() -> None:
    html = "<html><body><div id='app'>Loading...</div></body></html>"
    mock_resp = MagicMock(text=html, headers={"Content-Type": "text/html"})
    mock_resp.raise_for_status = MagicMock()
    not_found = MagicMock(status_code=404)

    with patch("pipeline.ingest.requests.get", side_effect=[mock_resp] + [not_found] * 10):
        with pytest.raises(ValueError, match="JavaScript-rendered"):
            fetch_docs("https://example.com/spa")


def test_fetch_docs_auto_discovers_openapi_on_js_page() -> None:
    spa_html = "<html><body><div id='app'>Loading</div></body></html>"
    spa_resp = MagicMock(text=spa_html, headers={"Content-Type": "text/html"})
    spa_resp.raise_for_status = MagicMock()

    openapi_bytes = json.dumps(
        {
            "openapi": "3.0.0",
            "info": {"title": "AutoDiscovered"},
            "servers": [{"url": "https://api.example.com"}],
            "paths": {"/users": {"get": {"summary": "Users", "responses": {"200": {"description": "OK"}}}}},
        }
    ).encode("utf-8")
    oa_resp = MagicMock(status_code=200, content=openapi_bytes)

    with patch("pipeline.ingest.requests.get", side_effect=[spa_resp, MagicMock(status_code=404), MagicMock(status_code=404), oa_resp]):
        result = fetch_docs("https://example.com/docs")

    assert "AutoDiscovered" in result
    assert "GET /users" in result


def test_fetch_docs_discovers_openapi_via_llms_txt_on_landing_page() -> None:
    landing_html = "<html><body><p>Welcome to API Docs. See /llms.txt for AI index. " + ("Overview text. " * 45) + "</p></body></html>"
    landing_resp = MagicMock(text=landing_html, headers={"Content-Type": "text/html"})
    landing_resp.raise_for_status = MagicMock()

    llms_resp = MagicMock(
        status_code=200,
        text="OpenAPI: https://example.com/openapi/spec.yaml",
        headers={"Content-Type": "text/plain"},
    )
    oa_yaml = b"openapi: 3.0.0\ninfo:\n  title: LlmsDiscovered\npaths:\n  /members:\n    get:\n      summary: Members\n      responses:\n        '200':\n          description: OK\n"
    oa_resp = MagicMock(status_code=200, content=oa_yaml)

    with patch("pipeline.ingest.requests.get", side_effect=[landing_resp, llms_resp, MagicMock(status_code=404), oa_resp]):
        result = fetch_docs("https://example.com/api-docs")

    assert "LlmsDiscovered" in result
    assert "GET /members" in result


def test_load_openapi_json_and_yaml() -> None:
    json_spec = json.dumps(
        {
            "openapi": "3.0.0",
            "info": {"title": "Demo JSON", "version": "1.0"},
            "servers": [{"url": "https://api.example.com"}],
            "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}},
            "paths": {
                "/users": {
                    "get": {
                        "summary": "List users",
                        "parameters": [{"name": "page_token", "in": "query"}],
                        "responses": {
                            "200": {
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "properties": {"collection": {"type": "array"}},
                                        }
                                    }
                                }
                            }
                        },
                    }
                }
            },
        }
    ).encode("utf-8")

    yaml_spec = b"""openapi: 3.0.0
info:
  title: Demo YAML
servers:
  - url: https://yaml.example.com
paths:
  /events:
    get:
      summary: List events
      responses:
        "200":
          description: OK
"""

    json_summary = load_openapi(json_spec)
    assert "https://api.example.com" in json_summary
    assert "GET /users" in json_summary
    assert "page_token(query)" in json_summary
    assert "collection" in json_summary

    yaml_summary = load_openapi(yaml_spec)
    assert "https://yaml.example.com" in yaml_summary
    assert "GET /events" in yaml_summary


def test_trim_text_keeps_keyword_sections_and_respects_limit() -> None:
    unrelated = "This paragraph has nothing relevant at all.\n\n"
    important = "Authentication requires a Bearer token. Rate limit returns 429.\n\n"
    text = (unrelated * 5) + important + (unrelated * 5)

    trimmed = trim_text(text, limit=100)
    assert len(trimmed) <= 100
    assert "Authentication requires a Bearer token" in trimmed
    assert "nothing relevant" not in trimmed
