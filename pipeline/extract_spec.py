"""API specification extraction module using OpenRouter LLM."""

import json
import logging
from pathlib import Path

from pydantic import ValidationError

from pipeline import llm
from pipeline.models import Spec

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "extract_spec.txt"


def extract_spec(docs_text: str, extra_instructions: str = "") -> Spec:
    """Extract a validated Spec object from API documentation text via OpenRouter."""
    system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
    extra_block = (
        f"\n\nAdditional user instructions:\n{extra_instructions.strip()}"
        if extra_instructions and extra_instructions.strip()
        else ""
    )
    user_prompt = (
        f"Extract the API specification from the following documentation:{extra_block}\n\n{docs_text}"
    )

    try:
        parsed = llm.chat_json(
            system=system_prompt,
            user=user_prompt,
            temperature=0.0,
            max_tokens=12000,
        )
        return Spec.model_validate(parsed)
    except ValidationError as exc:
        logger.warning("Spec schema validation failed on attempt 1: %s", exc)
        retry_prompt = (
            f"{user_prompt}\n\n"
            f"Your previous JSON output failed schema validation:\n{exc}\n\n"
            f"Previous JSON:\n{json.dumps(parsed)}\n\n"
            f"Fix the schema error and return ONLY a valid JSON object."
        )
        try:
            parsed_retry = llm.chat_json(
                system=system_prompt,
                user=retry_prompt,
                temperature=0.0,
                max_tokens=12000,
            )
            return Spec.model_validate(parsed_retry)
        except ValidationError as retry_exc:
            raise ValueError(f"Failed to extract a valid API Spec after retry: {retry_exc}") from retry_exc
    except llm.LLMError as exc:
        raise ValueError(f"Failed to extract a valid API Spec: {exc}") from exc
