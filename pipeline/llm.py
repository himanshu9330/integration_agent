"""Single OpenRouter (OpenAI-compatible) LLM client module for all model calls."""

import json
import logging
import os
import re
import time
from typing import Any

from dotenv import load_dotenv
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    NotFoundError,
    OpenAI,
    PermissionDeniedError,
    RateLimitError,
)

load_dotenv()
logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_TIMEOUT_SECONDS = 90.0
MAX_RETRIES = 4


class LLMError(Exception):
    """Plain-language error raised for OpenRouter configuration or API failures."""


def _get_config() -> tuple[str, str, str, float]:
    """Read OpenRouter configuration from environment variables."""
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    model = os.environ.get("OPENROUTER_MODEL", "").strip()
    base_url = os.environ.get("OPENROUTER_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    timeout_raw = os.environ.get("LLM_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)).strip()
    try:
        timeout = float(timeout_raw) if timeout_raw else DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        timeout = DEFAULT_TIMEOUT_SECONDS

    if not api_key:
        raise LLMError("OpenRouter API key is missing. Set OPENROUTER_API_KEY in .env.")
    if not model:
        raise LLMError("OpenRouter model is missing. Set OPENROUTER_MODEL in .env.")
    return api_key, model, base_url, timeout


def _build_client(api_key: str, base_url: str, timeout: float) -> OpenAI:
    """Create an OpenAI SDK client configured for OpenRouter."""
    return OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        default_headers={
            "HTTP-Referer": "http://localhost:8501",
            "X-Title": "AI Integration Builder",
        },
    )


def _extract_balanced_json(text: str) -> str:
    """Extract the first balanced {...} JSON object block from text."""
    start = text.find("{")
    if start == -1:
        return text.strip()

    depth = 0
    in_string = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]

    return text[start:].strip()


def clean_output(text: str) -> str:
    """Remove <think> blocks, reasoning preambles, and markdown code fences."""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()

    # If the model wrapped output in fenced code blocks, extract the largest block
    fence_matches = re.findall(
        r"```(?:json|python|py)?\s*\n(.*?)```",
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fence_matches:
        largest = max(fence_matches, key=len).strip()
        return largest

    # Strip any standalone opening/closing fence lines if partially fenced
    cleaned = re.sub(r"^```(?:json|python|py)?\s*\n?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n?```\s*$", "", cleaned)
    return cleaned.strip()


def _chat_messages(
    messages: list[dict[str, str]],
    temperature: float = 0.0,
    max_tokens: int = 4000,
) -> str:
    """Send a chat completion request with retry/backoff on transient errors."""
    api_key, model, base_url, timeout = _get_config()
    client = _build_client(api_key=api_key, base_url=base_url, timeout=timeout)

    logger.debug("LLM request messages=%s", messages)

    backoff = 1.0
    for attempt in range(MAX_RETRIES + 1):
        start_time = time.perf_counter()
        try:
            response = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            elapsed = time.perf_counter() - start_time
            usage = getattr(response, "usage", None)
            prompt_tokens = getattr(usage, "prompt_tokens", "unknown")
            completion_tokens = getattr(usage, "completion_tokens", "unknown")
            logger.info(
                "Model=%s | prompt_tokens=%s | completion_tokens=%s | time=%.2fs",
                model,
                prompt_tokens,
                completion_tokens,
                elapsed,
            )

            choices = getattr(response, "choices", None) or []
            content = getattr(getattr(choices[0], "message", None), "content", None) if choices else None
            if not content or not str(content).strip():
                raise LLMError("OpenRouter returned an empty response.")
            return str(content)

        except (AuthenticationError, PermissionDeniedError) as exc:
            raise LLMError("OpenRouter key is invalid or lacks permission.") from exc
        except NotFoundError as exc:
            raise LLMError(f"OpenRouter model '{model}' was not found or is unavailable.") from exc
        except RateLimitError as exc:
            if attempt == MAX_RETRIES:
                raise LLMError("OpenRouter rate limit exceeded after retries.") from exc
            logger.warning("OpenRouter rate limited (attempt %d/%d); retrying in %.1fs", attempt + 1, MAX_RETRIES + 1, backoff)
            time.sleep(backoff)
            backoff *= 2
        except APITimeoutError as exc:
            if attempt == MAX_RETRIES:
                raise LLMError(f"OpenRouter request timed out after {timeout:.0f}s.") from exc
            logger.warning("OpenRouter timeout (attempt %d/%d); retrying in %.1fs", attempt + 1, MAX_RETRIES + 1, backoff)
            time.sleep(backoff)
            backoff *= 2
        except APIConnectionError as exc:
            if attempt == MAX_RETRIES:
                raise LLMError("Could not connect to OpenRouter.") from exc
            logger.warning("OpenRouter connection error (attempt %d/%d); retrying in %.1fs", attempt + 1, MAX_RETRIES + 1, backoff)
            time.sleep(backoff)
            backoff *= 2
        except APIStatusError as exc:
            status = getattr(exc, "status_code", 0)
            if status in (400, 401, 403):
                if status in (401, 403):
                    raise LLMError("OpenRouter key is invalid or lacks permission.") from exc
                raise LLMError(f"OpenRouter rejected the request (HTTP {status}).") from exc
            if status == 404:
                raise LLMError(f"OpenRouter model '{model}' was not found or is unavailable.") from exc
            if status == 429 or status >= 500:
                if attempt == MAX_RETRIES:
                    if status == 429:
                        raise LLMError("OpenRouter rate limit exceeded after retries.") from exc
                    raise LLMError(f"OpenRouter server error (HTTP {status}) after retries.") from exc
                logger.warning("OpenRouter HTTP %d (attempt %d/%d); retrying in %.1fs", status, attempt + 1, MAX_RETRIES + 1, backoff)
                time.sleep(backoff)
                backoff *= 2
            else:
                raise LLMError(f"OpenRouter request failed (HTTP {status}).") from exc

    raise LLMError("OpenRouter request failed after retries.")


def chat(
    system: str,
    user: str,
    temperature: float = 0.0,
    max_tokens: int = 4000,
) -> str:
    """Send a system + user prompt to OpenRouter and return raw text content."""
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    return _chat_messages(messages, temperature=temperature, max_tokens=max_tokens)


def chat_json(
    system: str,
    user: str,
    temperature: float = 0.0,
    max_tokens: int = 4000,
) -> dict[str, Any]:
    """Request a JSON object from OpenRouter, cleaning output and retrying once on parse error."""
    json_system = f"{system.rstrip()}\n\nReturn ONLY a JSON object."
    messages: list[dict[str, str]] = [
        {"role": "system", "content": json_system},
        {"role": "user", "content": user},
    ]

    last_error: Exception | None = None
    for attempt in range(2):
        raw = _chat_messages(messages, temperature=temperature, max_tokens=max_tokens)
        cleaned = clean_output(raw)
        candidate = _extract_balanced_json(cleaned)
        try:
            parsed = json.loads(candidate)
            if not isinstance(parsed, dict):
                raise ValueError("Expected a JSON object at top level.")
            return parsed
        except (json.JSONDecodeError, ValueError) as exc:
            last_error = exc
            logger.warning("chat_json parse failed on attempt %d: %s", attempt + 1, exc)
            if attempt == 0:
                messages.append({"role": "assistant", "content": raw})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Your previous output could not be parsed as valid JSON ({exc}).\n"
                            f"Return ONLY a corrected JSON object with no markdown or commentary."
                        ),
                    }
                )

    raise LLMError(f"Model failed to return valid JSON after retry: {last_error}") from last_error


def check_connection() -> tuple[bool, str]:
    """Verify OpenRouter API key and model availability with a minimal prompt."""
    try:
        reply = chat(
            system="You are a health check assistant.",
            user="Reply with OK",
            temperature=0.0,
            max_tokens=16,
        )
        return True, f"Connected ({reply.strip()[:40]})"
    except LLMError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"OpenRouter connection check failed: {exc}"
