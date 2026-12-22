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
    """Build a plain-text summary of failed checks, stderr tail (40 lines), and mock requests."""
    lines: list[str] = []
    for check in validation:
        if check.status == "fail":
            lines.append(f"- Validation FAIL [{check.check}]: {check.detail}")
    for scenario in sandbox:
        if not scenario.passed:
            lines.append(
                f"- Sandbox FAIL [{scenario.name}] (exit_code={scenario.exit_code}): {scenario.detail}"
            )
            stderr_source = scenario.stderr or scenario.logs
            if stderr_source:
                tail = "\n".join(stderr_source.splitlines()[-40:])
                lines.append(f"  Stderr tail:\n{tail}")
            if scenario.mock_requests:
                lines.append(f"  Mock requests: {scenario.mock_requests[:20]}")
    return "\n".join(lines) if lines else "Unknown validation or sandbox failure."


def _generate_validate_sandbox(
    spec: Spec,
    options: GenerationOptions | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[str, Path | None, list[dict[str, Any]], bool, str | None]:
    """Run generate -> validate -> sandbox with up to MAX_ATTEMPTS fix iterations."""
    code = ""
    code_path: Path | None = None
    attempts: list[dict[str, Any]] = []
    issues_text = ""

    for attempt_num in range(1, MAX_ATTEMPTS + 1):
        _notify(progress, f"attempt:{attempt_num}/{MAX_ATTEMPTS}")
        if attempt_num == 1:
            _notify(progress, "generate_code")
            code = generate_code(spec, options=options)
        else:
            _notify(progress, "fix_code")
            prev_code = code
            code = fix_code(code, issues_text)
            if code.strip() == prev_code.strip():
                logger.warning("Auto-fix stopped early at attempt %d/%d: identical code returned.", attempt_num, MAX_ATTEMPTS)
                return (
                    code,
                    code_path,
                    attempts,
                    False,
                    "Auto-fix stopped early: model returned identical code twice.",
                )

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
                "attempt": attempt_num,
                "path": str(code_path),
                "validation": [c.model_dump() for c in val_results],
                "sandbox": [s.model_dump() for s in sandbox_results],
            }
        )

        sandbox_passed = bool(sandbox_results) and all(s.passed for s in sandbox_results)
        if not has_val_fail and sandbox_passed:
            return code, code_path, attempts, True, None

        issues_text = _format_issues(val_results, sandbox_results)
        logger.warning("Attempt %d/%d did not pass:\n%s", attempt_num, MAX_ATTEMPTS, issues_text)

    return code, code_path, attempts, False, "Validation or sandbox checks failed after 3 attempts."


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
        spec = extract_spec(trimmed_docs, extra_instructions=opts.extra_instructions)

        if not any(spec.endpoints.values()):
            return {
                "spec": spec.model_dump(),
                "code": "",
                "path": None,
                "attempts": [],
                "status": "failed",
                "error": (
                    "No GET endpoints were found in the documentation "
                    "(the site may be JavaScript-rendered). Please upload an OpenAPI JSON/YAML file "
                    "or add endpoints in the Spec tab."
                ),
            }

        code, code_path, attempts, passed, err_msg = _generate_validate_sandbox(spec, opts, progress)
        return {
            "spec": spec.model_dump(),
            "code": code,
            "path": str(code_path) if code_path else None,
            "attempts": attempts,
            "status": "sandbox_passed" if passed else "failed",
            "error": err_msg,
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
        code, code_path, attempts, passed, err_msg = _generate_validate_sandbox(spec, opts, progress)
        return {
            "spec": spec.model_dump(),
            "code": code,
            "path": str(code_path) if code_path else None,
            "attempts": attempts,
            "status": "sandbox_passed" if passed else "failed",
            "error": err_msg,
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
