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
DEFAULT_REASONING_MODE = "off"
MAX_RETRIES = 4
EMPTY_RESPONSE_ATTEMPTS = 3


class LLMError(Exception):
    """Plain-language error raised for OpenRouter configuration or API failures."""


def _get_config() -> tuple[str, str, str, float, str]:
    """Read OpenRouter configuration from environment variables."""
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    model = os.environ.get("OPENROUTER_MODEL", "").strip()
    base_url = os.environ.get("OPENROUTER_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    reasoning_mode = os.environ.get("LLM_REASONING_MODE", DEFAULT_REASONING_MODE).strip().lower() or DEFAULT_REASONING_MODE
    if reasoning_mode not in ("off", "low", "default"):
        reasoning_mode = DEFAULT_REASONING_MODE

    timeout_raw = os.environ.get("LLM_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)).strip()
    try:
        timeout = float(timeout_raw) if timeout_raw else DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        timeout = DEFAULT_TIMEOUT_SECONDS

    if not api_key:
        raise LLMError("OpenRouter API key is missing. Set OPENROUTER_API_KEY in .env.")
    if not model:
        raise LLMError("OpenRouter model is missing. Set OPENROUTER_MODEL in .env.")
    return api_key, model, base_url, timeout, reasoning_mode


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


def _reasoning_extra_body(mode: str) -> dict[str, Any] | None:
    """Build OpenRouter extra_body reasoning config for the requested mode."""
    if mode == "off":
        return {"reasoning": {"enabled": False}}
    if mode == "low":
        return {"reasoning": {"effort": "low"}}
    return None


def _extract_reasoning_text(message: Any) -> str:
    """Read reasoning or reasoning_content from a response message if present."""
    for attr in ("reasoning", "reasoning_content"):
        val = getattr(message, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_from_reasoning(reasoning_text: str) -> str:
    """Extract the final JSON object or code block from reasoning text as a last resort."""
    if not reasoning_text:
        return ""

    fence_matches = re.findall(
        r"```(?:json|python|py)?\s*\n(.*?)```",
        reasoning_text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fence_matches:
        return fence_matches[-1].strip()

    # Try extracting the last balanced JSON object in reasoning text
    last_brace = reasoning_text.rfind("}")
    if last_brace != -1:
        for idx in range(len(reasoning_text)):
            if reasoning_text[idx] == "{":
                candidate = _extract_balanced_json(reasoning_text[idx:])
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        return candidate
                except json.JSONDecodeError:
                    continue

    # Check for Python code start
    lines = reasoning_text.splitlines()
    for idx, line in enumerate(lines):
        if re.match(r"^(?:import |from |class |def )", line.strip()):
            return "\n".join(lines[idx:]).strip()

    return ""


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

    fence_matches = re.findall(
        r"```(?:json|python|py)?\s*\n(.*?)```",
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fence_matches:
        return max(fence_matches, key=len).strip()

    cleaned = re.sub(r"^```(?:json|python|py)?\s*\n?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n?```\s*$", "", cleaned)
    return cleaned.strip()


def _create_completion(
    client: OpenAI,
    model: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    reasoning_mode: str,
) -> Any:
    """Call chat.completions.create with reasoning extra_body and fallback on 400 rejection."""
    extra_body = _reasoning_extra_body(reasoning_mode)
    try:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if extra_body is not None:
            kwargs["extra_body"] = extra_body
        return client.chat.completions.create(**kwargs)
    except APIStatusError as exc:
        if getattr(exc, "status_code", 0) == 400 and reasoning_mode == "off":
            logger.warning("Provider rejected reasoning=off for %s; retrying with reasoning effort=low", model)
            try:
                return client.chat.completions.create(
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    extra_body={"reasoning": {"effort": "low"}},
                )
            except APIStatusError as low_exc:
                if getattr(low_exc, "status_code", 0) == 400:
                    logger.warning("Provider rejected reasoning effort=low for %s; retrying without extra_body", model)
                    return client.chat.completions.create(
                        model=model,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                raise
        raise


def _chat_messages(
    messages: list[dict[str, str]],
    temperature: float = 0.0,
    max_tokens: int = 12000,
) -> str:
    """Send a chat completion request with retry/backoff on transient and empty errors."""
    api_key, model, base_url, timeout, reasoning_mode = _get_config()
    client = _build_client(api_key=api_key, base_url=base_url, timeout=timeout)

    logger.debug("LLM request messages=%s", messages)

    backoff = 1.0
    empty_attempts = 0
    current_max_tokens = max_tokens
    last_finish_reason = "unknown"

    for attempt in range(MAX_RETRIES + 1):
        start_time = time.perf_counter()
        try:
            response = _create_completion(
                client=client,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=current_max_tokens,
                reasoning_mode=reasoning_mode,
            )
            elapsed = time.perf_counter() - start_time
            usage = getattr(response, "usage", None)
            prompt_tokens = getattr(usage, "prompt_tokens", "unknown")
            completion_tokens = getattr(usage, "completion_tokens", "unknown")

            choices = getattr(response, "choices", None) or []
            choice0 = choices[0] if choices else None
            finish_reason = getattr(choice0, "finish_reason", None) or "unknown"
            last_finish_reason = str(finish_reason)
            message = getattr(choice0, "message", None)
            raw_content = getattr(message, "content", None)
            content_str = str(raw_content).strip() if raw_content is not None else ""
            reasoning_text = _extract_reasoning_text(message) if message is not None else ""

            logger.info(
                "Model=%s | prompt_tokens=%s | completion_tokens=%s | finish_reason=%s | content_empty=%s | has_reasoning=%s | time=%.2fs",
                model,
                prompt_tokens,
                completion_tokens,
                finish_reason,
                not bool(content_str),
                bool(reasoning_text),
                elapsed,
            )

            if content_str:
                return str(raw_content)

            # Last resort: extract JSON or code block from reasoning field if content is empty
            if reasoning_text:
                extracted = _extract_from_reasoning(reasoning_text)
                if extracted:
                    logger.warning("Extracted fallback output from reasoning field for model=%s", model)
                    return extracted

            # Retry with higher max_tokens if truncated by length, or retry empty response
            empty_attempts += 1
            if empty_attempts >= EMPTY_RESPONSE_ATTEMPTS:
                raise LLMError(
                    f"OpenRouter model '{model}' returned an empty response after {EMPTY_RESPONSE_ATTEMPTS} attempts "
                    f"(finish_reason={last_finish_reason})."
                )

            if finish_reason == "length" and current_max_tokens < 24000:
                current_max_tokens = min(current_max_tokens * 2, 24000)
                logger.warning(
                    "Empty content with finish_reason=length for %s; retrying with max_tokens=%d",
                    model,
                    current_max_tokens,
                )
            else:
                logger.warning(
                    "Empty content from %s (attempt %d/%d, finish_reason=%s); retrying in %.1fs",
                    model,
                    empty_attempts,
                    EMPTY_RESPONSE_ATTEMPTS,
                    finish_reason,
                    backoff,
                )
                time.sleep(backoff)
                backoff *= 2
            continue

        except LLMError:
            raise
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
            if status == 402:
                raise LLMError(
                    "OpenRouter credit limit reached (HTTP 402): insufficient credits for this model/max_tokens. "
                    "Add credits or switch OPENROUTER_MODEL in .env to a :free model (e.g. nvidia/nemotron-3-ultra-550b-a55b:free)."
                ) from exc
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

    raise LLMError(
        f"OpenRouter model '{model}' returned an empty response (finish_reason={last_finish_reason})."
    )


def chat(
    system: str,
    user: str,
    temperature: float = 0.0,
    max_tokens: int = 12000,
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
    max_tokens: int = 12000,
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
            max_tokens=128,
        )
        return True, f"Connected ({reply.strip()[:40]})"
    except LLMError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"OpenRouter connection check failed: {exc}"
