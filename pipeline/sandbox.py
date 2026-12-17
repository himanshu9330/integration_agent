"""Sandboxed execution and verification module for generated integrations."""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import requests

from pipeline.models import GenerationOptions, ScenarioResult, Spec

logger = logging.getLogger(__name__)

MOCK_BASE_URL = "http://localhost:8001"
MOCK_API_TOKEN = "test-token"
SCENARIOS = ("normal", "rate_limit", "server_error")
TIMEOUT_SECONDS = 30


def _configure_mock_server(base_url: str, spec: Spec) -> None:
    """Push the extracted Spec to the mock server before running scenarios."""
    resp = requests.post(f"{base_url}/__configure", json=spec.model_dump(), timeout=5)
    resp.raise_for_status()


def _reset_mock_server(base_url: str) -> None:
    """Reset mock server counters and request logs before a scenario."""
    resp = requests.post(f"{base_url}/__reset", timeout=5)
    resp.raise_for_status()


def _fetch_mock_requests(base_url: str) -> dict[str, Any]:
    """Fetch recorded API requests and served counts from the mock server."""
    resp = requests.get(f"{base_url}/__requests", timeout=5)
    resp.raise_for_status()
    return resp.json()


def _logs_show_retry(logs: str) -> bool:
    """Check whether combined logs indicate a retry occurred."""
    lower = logs.lower()
    return any(token in lower for token in ("retry", "429", "500", "sleeping", "backoff"))


def _parse_client_output(stdout: str) -> dict[str, Any] | None:
    """Parse the last JSON summary line printed by the generated client."""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                if isinstance(data, dict):
                    return data
            except json.JSONDecodeError:
                continue
    return None


def _build_sandbox_env(base_url: str, scenario: str, spec: Spec | None = None) -> dict[str, str]:
    """Construct a minimal subprocess environment without host credentials."""
    allowed_system_vars = ("PATH", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "WINDIR")
    env = {k: os.environ[k] for k in allowed_system_vars if k in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    env["BASE_URL"] = base_url
    env["API_TOKEN"] = MOCK_API_TOKEN
    env["API_KEY"] = MOCK_API_TOKEN
    env["CLIENT_ID"] = "mock-client-id"
    env["CLIENT_SECRET"] = "mock-client-secret"
    env["REFRESH_TOKEN"] = "mock-refresh-token"
    env["BASIC_USERNAME"] = "test-user"
    env["BASIC_PASSWORD"] = MOCK_API_TOKEN
    if spec and spec.auth and spec.auth.token_url:
        env["TOKEN_URL"] = f"{base_url}/oauth/token"
    if scenario != "normal":
        env["MOCK_MODE"] = scenario
    return env


def run_in_sandbox(
    code_path: str | Path,
    spec: Spec | None = None,
    options: GenerationOptions | None = None,
    base_url: str = MOCK_BASE_URL,
    timeout_seconds: int = TIMEOUT_SECONDS,
) -> list[ScenarioResult]:
    """Run generated client script against the spec-driven mock server across 3 scenarios."""
    script_path = Path(code_path)
    opts = options or GenerationOptions()
    results: list[ScenarioResult] = []

    if spec is not None:
        try:
            _configure_mock_server(base_url, spec)
        except requests.RequestException as exc:
            return [
                ScenarioResult(
                    name=scenario,
                    passed=False,
                    logs="",
                    detail=f"Failed to configure mock server at {base_url}: {exc}",
                )
                for scenario in SCENARIOS
            ]

    for scenario in SCENARIOS:
        try:
            _reset_mock_server(base_url)
        except requests.RequestException as exc:
            results.append(
                ScenarioResult(
                    name=scenario,
                    passed=False,
                    logs="",
                    detail=f"Failed to reset mock server at {base_url}: {exc}",
                )
            )
            continue

        env = _build_sandbox_env(base_url=base_url, scenario=scenario, spec=spec)
        proc = subprocess.Popen(
            [sys.executable, str(script_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout_seconds)
            returncode = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            combined = f"{stdout}\n{stderr}".strip()
            logger.error("Scenario '%s' timed out after %ds and was killed", scenario, timeout_seconds)
            results.append(
                ScenarioResult(
                    name=scenario,
                    passed=False,
                    logs=combined,
                    detail=f"Timed out after {timeout_seconds}s (process killed).",
                )
            )
            continue

        combined_logs = f"{stdout}\n{stderr}".strip()
        failures: list[str] = []
        parsed = _parse_client_output(stdout)

        if returncode != 0:
            failures.append(f"Non-zero exit code: {returncode}")

        if scenario in ("rate_limit", "server_error") and not _logs_show_retry(combined_logs):
            failures.append("Logs did not show retry handling")

        try:
            mock_info = _fetch_mock_requests(base_url)
            recorded = mock_info.get("requests", [])
            served = mock_info.get("served", {})
            if not recorded:
                failures.append("No API requests were recorded by mock server")
            else:
                non_get = [
                    req for req in recorded
                    if req.get("method") != "GET" and not req.get("path", "").endswith("/token")
                ]
                if non_get:
                    failures.append(f"Non-GET requests detected: {non_get}")

            if parsed is None:
                failures.append("Client did not print valid JSON summary")
            else:
                if opts.users_retrieval and spec and spec.endpoints.get("list_users"):
                    expected_u = served.get("users", 0)
                    got_u = parsed.get("users_count")
                    if expected_u and got_u != expected_u:
                        failures.append(f"Users count mismatch: client={got_u}, mock_served={expected_u}")
                if opts.usage_retrieval and spec and spec.endpoints.get("list_usage"):
                    expected_e = served.get("usage", 0)
                    got_e = parsed.get("events_count")
                    if expected_e and got_e != expected_e:
                        failures.append(f"Usage count mismatch: client={got_e}, mock_served={expected_e}")
        except requests.RequestException as exc:
            failures.append(f"Failed to verify mock server request log: {exc}")

        passed = len(failures) == 0
        detail = "All scenario checks passed." if passed else "; ".join(failures)
        logger.info("Scenario '%s' passed=%s (%s)", scenario, passed, detail)
        results.append(
            ScenarioResult(
                name=scenario,
                passed=passed,
                logs=combined_logs,
                detail=detail,
                users_preview=(parsed or {}).get("users_preview", [])[:5],
                usage_preview=(parsed or {}).get("usage_preview", [])[:5],
            )
        )

    return results
