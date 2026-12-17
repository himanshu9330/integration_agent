"""End-to-end pipeline orchestration module."""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pipeline.extract_spec import extract_spec
from pipeline.generate_code import fix_code, generate_code, save_code
from pipeline.ingest import fetch_docs, load_openapi, trim_text
from pipeline.models import CheckResult, GenerationOptions, ScenarioResult, Spec
from pipeline.sandbox import run_in_sandbox
from pipeline.validate import validate

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3


def _notify(progress: Callable[[str], None] | None, stage: str) -> None:
    """Invoke the optional progress callback with the current stage name."""
    if progress is not None:
        progress(stage)


def _format_issues(
    validation: list[CheckResult],
    sandbox: list[ScenarioResult],
) -> str:
    """Build a plain-text summary of failed validation checks and sandbox scenarios."""
    lines: list[str] = []
    for check in validation:
        if check.status == "fail":
            lines.append(f"- Validation FAIL [{check.check}]: {check.detail}")
    for scenario in sandbox:
        if not scenario.passed:
            lines.append(f"- Sandbox FAIL [{scenario.name}]: {scenario.detail}")
            if scenario.logs:
                lines.append(f"  Logs:\n{scenario.logs[-1000:]}")
    return "\n".join(lines) if lines else "Unknown validation or sandbox failure."


def _generate_validate_sandbox(
    spec: Spec,
    options: GenerationOptions | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[str, Path | None, list[dict[str, Any]], bool]:
    """Run generate -> validate -> sandbox with up to MAX_ATTEMPTS fix iterations."""
    code = ""
    code_path: Path | None = None
    attempts: list[dict[str, Any]] = []
    issues_text = ""

    for attempt_num in range(1, MAX_ATTEMPTS + 1):
        if attempt_num == 1:
            _notify(progress, "generate_code")
            code = generate_code(spec, options=options)
        else:
            _notify(progress, "fix_code")
            code = fix_code(code, issues_text)

        code_path = save_code(code, spec.app_name)

        _notify(progress, "validate")
        val_results = validate(code, spec)
        has_val_fail = any(c.status == "fail" for c in val_results)

        if has_val_fail:
            sandbox_results: list[ScenarioResult] = []
        else:
            _notify(progress, "sandbox")
            sandbox_results = run_in_sandbox(code_path, spec=spec, options=options)

        attempts.append(
            {
                "validation": [c.model_dump() for c in val_results],
                "sandbox": [s.model_dump() for s in sandbox_results],
            }
        )

        sandbox_passed = bool(sandbox_results) and all(s.passed for s in sandbox_results)
        if not has_val_fail and sandbox_passed:
            return code, code_path, attempts, True

        issues_text = _format_issues(val_results, sandbox_results)
        logger.warning("Attempt %d/%d did not pass:\n%s", attempt_num, MAX_ATTEMPTS, issues_text)

    return code, code_path, attempts, False


def run_pipeline(
    url: str | None = None,
    openapi_bytes: bytes | None = None,
    options: GenerationOptions | dict[str, Any] | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the full integration builder pipeline from docs/OpenAPI to sandbox verification."""
    spec: Spec | None = None
    code = ""
    code_path: Path | None = None
    attempts: list[dict[str, Any]] = []

    try:
        opts = options if isinstance(options, GenerationOptions) else GenerationOptions.model_validate(options or {})

        _notify(progress, "ingest")
        if openapi_bytes is not None:
            raw_docs = load_openapi(openapi_bytes)
        elif url:
            raw_docs = fetch_docs(url)
        else:
            raise ValueError("Either url or openapi_bytes must be provided.")

        _notify(progress, "trim")
        trimmed_docs = trim_text(raw_docs)

        _notify(progress, "extract_spec")
        spec = extract_spec(trimmed_docs)

        code, code_path, attempts, passed = _generate_validate_sandbox(spec, opts, progress)
        return {
            "spec": spec.model_dump(),
            "code": code,
            "path": str(code_path) if code_path else None,
            "attempts": attempts,
            "status": "sandbox_passed" if passed else "failed",
            "error": None if passed else "Validation or sandbox checks failed after 3 attempts.",
        }
    except Exception as exc:
        logger.error("Pipeline failed: %s", exc)
        return {
            "spec": spec.model_dump() if spec is not None else None,
            "code": code,
            "path": str(code_path) if code_path else None,
            "attempts": attempts,
            "status": "failed",
            "error": str(exc),
        }


def regenerate_from_spec(
    spec_dict: dict[str, Any],
    options: GenerationOptions | dict[str, Any] | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Regenerate, validate, and sandbox-test a client from an edited Spec dictionary."""
    spec: Spec | None = None
    code = ""
    code_path: Path | None = None
    attempts: list[dict[str, Any]] = []

    try:
        opts = options if isinstance(options, GenerationOptions) else GenerationOptions.model_validate(options or {})
        spec = Spec.model_validate(spec_dict)
        code, code_path, attempts, passed = _generate_validate_sandbox(spec, opts, progress)
        return {
            "spec": spec.model_dump(),
            "code": code,
            "path": str(code_path) if code_path else None,
            "attempts": attempts,
            "status": "sandbox_passed" if passed else "failed",
            "error": None if passed else "Validation or sandbox checks failed after 3 attempts.",
        }
    except Exception as exc:
        logger.error("Regeneration from spec failed: %s", exc)
        return {
            "spec": spec.model_dump() if spec is not None else spec_dict,
            "code": code,
            "path": str(code_path) if code_path else None,
            "attempts": attempts,
            "status": "failed",
            "error": str(exc),
        }
