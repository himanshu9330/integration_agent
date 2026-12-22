"""Unit tests for pipeline.llm (OpenRouter OpenAI-compatible client)."""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from openai import APITimeoutError, APIStatusError, AuthenticationError, RateLimitError

from pipeline import llm

ENV_VARS = {
    "OPENROUTER_API_KEY": "or-test-key",
    "OPENROUTER_MODEL": "nvidia/llama-3.1-nemotron-70b-instruct",
    "OPENROUTER_BASE_URL": "https://openrouter.ai/api/v1",
    "LLM_TIMEOUT_SECONDS": "15",
}


def _resp(content: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=6),
    )


def _http_resp(status: int) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.headers = {}
    return resp


def test_chat_success() -> None:
    mock_client = MagicMock()
    mock_client.chat.completions.create.return_value = _resp("Hello world")

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        out = llm.chat("sys", "usr", temperature=0.1, max_tokens=100)

    assert out == "Hello world"
    mock_client.chat.completions.create.assert_called_once()


def test_chat_429_retries_then_succeeds() -> None:
    mock_client = MagicMock()
    err_429 = RateLimitError("rate limited", response=_http_resp(429), body={})
    mock_client.chat.completions.create.side_effect = [err_429, _resp("OK")]

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client), \
         patch("pipeline.llm.time.sleep", return_value=None):
        out = llm.chat("sys", "usr")

    assert out == "OK"
    assert mock_client.chat.completions.create.call_count == 2


def test_chat_401_no_retry_raises_clean_error() -> None:
    mock_client = MagicMock()
    err_401 = AuthenticationError("bad key", response=_http_resp(401), body={})
    mock_client.chat.completions.create.side_effect = err_401

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        with pytest.raises(llm.LLMError, match="invalid"):
            llm.chat("sys", "usr")

    assert mock_client.chat.completions.create.call_count == 1


def test_chat_402_no_retry_raises_credit_error() -> None:
    mock_client = MagicMock()
    err_402 = APIStatusError("Payment Required", response=_http_resp(402), body={})
    mock_client.chat.completions.create.side_effect = err_402

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        with pytest.raises(llm.LLMError, match="HTTP 402"):
            llm.chat("sys", "usr")

    assert mock_client.chat.completions.create.call_count == 1


def test_chat_empty_response_raises_llm_error() -> None:
    mock_client = MagicMock()
    mock_client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="   "))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=0),
    )

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client), \
         patch("pipeline.llm.time.sleep", return_value=None):
        with pytest.raises(llm.LLMError, match="empty response"):
            llm.chat("sys", "usr")

    assert mock_client.chat.completions.create.call_count == llm.EMPTY_RESPONSE_ATTEMPTS


def test_chat_extracts_from_reasoning_field_when_content_empty() -> None:
    mock_client = MagicMock()
    mock_client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(
                    content="",
                    reasoning='Let me check.\n```json\n{"app_name": "FromReasoning"}\n```',
                ),
            )
        ],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=25),
    )

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        parsed = llm.chat_json("sys", "usr")

    assert parsed == {"app_name": "FromReasoning"}


def test_chat_length_truncation_retries_with_higher_max_tokens() -> None:
    mock_client = MagicMock()
    mock_client.chat.completions.create.side_effect = [
        SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="length", message=SimpleNamespace(content=""))],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=100),
        ),
        _resp("OK"),
    ]

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        out = llm.chat("sys", "usr", max_tokens=100)

    assert out == "OK"
    assert mock_client.chat.completions.create.call_args_list[1].kwargs["max_tokens"] == 200


def test_chat_timeout_raises_llm_error_after_retries() -> None:
    mock_client = MagicMock()
    mock_client.chat.completions.create.side_effect = APITimeoutError(request=MagicMock())

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client), \
         patch("pipeline.llm.time.sleep", return_value=None):
        with pytest.raises(llm.LLMError, match="timed out"):
            llm.chat("sys", "usr")

    assert mock_client.chat.completions.create.call_count == llm.MAX_RETRIES + 1


def test_clean_output_strips_think_tags_and_code_fences() -> None:
    raw = "<think>Let me reason about this...</think>\n```json\n{\"a\": 1}\n```\n"
    assert llm.clean_output(raw) == '{"a": 1}'


def test_chat_json_extracts_balanced_json_with_surrounding_text() -> None:
    mock_client = MagicMock()
    mock_client.chat.completions.create.return_value = _resp(
        "<think>thinking</think>Here is the result:\n{\"app_name\": \"Demo\", \"nested\": {\"k\": 1}}\nDone."
    )

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        parsed = llm.chat_json("sys", "usr")

    assert parsed == {"app_name": "Demo", "nested": {"k": 1}}


def test_chat_json_retries_once_on_bad_json_then_succeeds() -> None:
    mock_client = MagicMock()
    mock_client.chat.completions.create.side_effect = [
        _resp("not json at all"),
        _resp('{"app_name": "Fixed"}'),
    ]

    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        parsed = llm.chat_json("sys", "usr")

    assert parsed == {"app_name": "Fixed"}
    assert mock_client.chat.completions.create.call_count == 2


def test_check_connection_handles_missing_key_and_success() -> None:
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "", "OPENROUTER_MODEL": ""}, clear=False):
        ok, msg = llm.check_connection()
    assert ok is False and "missing" in msg.lower()

    mock_client = MagicMock()
    mock_client.chat.completions.create.return_value = _resp("OK")
    with patch.dict(os.environ, ENV_VARS, clear=False), \
         patch("pipeline.llm._build_client", return_value=mock_client):
        ok, msg = llm.check_connection()
    assert ok is True and "OK" in msg
