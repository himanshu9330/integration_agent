"""Unit tests for pipeline.extract_spec."""

import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from pipeline.extract_spec import extract_spec

ENV_VARS = {
    "OPENROUTER_API_KEY": "or-test-key",
    "OPENROUTER_MODEL": "nvidia/llama-3.1-nemotron-70b-instruct",
}


def _mock_response(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=120, completion_tokens=60),
    )


def test_extract_spec_strips_code_fences_and_parses_json() -> None:
    payload = json.dumps(
        {
            "app_name": "Calendly",
            "base_url": "https://api.calendly.com",
            "auth": {"type": "bearer_token", "header": "Authorization"},
            "endpoints": {
                "current_user": {"method": "GET", "path": "/users/me"},
            },
        }
    )
    mock_client = MagicMock()
    mock_client.chat.completions.create.return_value = _mock_response(f"```json\n{payload}\n```")

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        spec = extract_spec("Sample API docs")

    assert spec.app_name == "Calendly"
    assert spec.endpoints["current_user"].path == "/users/me"
    assert spec.endpoints["list_users"] is None


def test_extract_spec_retries_once_on_invalid_json_or_schema() -> None:
    valid_payload = json.dumps({"app_name": "RetriedApp"})
    mock_client = MagicMock()
    mock_client.chat.completions.create.side_effect = [
        _mock_response("not valid json"),
        _mock_response(valid_payload),
    ]

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        spec = extract_spec("Sample API docs")

    assert spec.app_name == "RetriedApp"
    assert mock_client.chat.completions.create.call_count == 2


def test_extract_spec_raises_after_retry_fails() -> None:
    mock_client = MagicMock()
    mock_client.chat.completions.create.side_effect = [
        _mock_response("{bad"),
        _mock_response("{still bad"),
    ]

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        with pytest.raises(ValueError, match="Failed to extract"):
            extract_spec("Sample API docs")
