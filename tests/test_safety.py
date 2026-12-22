"""Safety tests verifying sandbox isolation, credential scrubbing, early-stop, and template sandbox pass."""

import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from pipeline.models import CheckResult, Spec
from pipeline.orchestrator import run_pipeline
from pipeline.sandbox import MOCK_API_TOKEN, MOCK_BASE_URL, _build_sandbox_env, ensure_mock_server, run_in_sandbox
from pipeline.validate import validate


def test_sandbox_env_excludes_host_credentials() -> None:
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-real-secret", "REAL_PROD_TOKEN": "secret-xyz"}):
        env = _build_sandbox_env(MOCK_BASE_URL, "normal")

    assert env["BASE_URL"] == MOCK_BASE_URL
    assert env["API_TOKEN"] == MOCK_API_TOKEN
    assert "OPENROUTER_API_KEY" not in env
    assert "REAL_PROD_TOKEN" not in env


def test_orchestrator_stops_early_when_no_endpoints_extracted() -> None:
    empty_spec = Spec(app_name="JSSite")
    with patch("pipeline.orchestrator.fetch_docs", return_value="docs " * 200), \
         patch("pipeline.orchestrator.extract_spec", return_value=empty_spec), \
         patch("pipeline.orchestrator.generate_code") as mock_gen:
        res = run_pipeline(url="https://example.com/js-docs")

    assert res["status"] == "failed"
    assert "No GET endpoints were found" in res["error"]
    assert res["spec"]["app_name"] == "JSSite"
    assert mock_gen.call_count == 0


def test_orchestrator_blocks_sandbox_when_validation_fails() -> None:
    with patch("pipeline.orchestrator.fetch_docs", return_value="docs " * 200), \
         patch("pipeline.orchestrator.extract_spec", return_value=Spec(app_name="SafetyDemo", endpoints={"list_users": {"method": "GET", "path": "/users"}})), \
         patch("pipeline.orchestrator.generate_code", return_value="import subprocess\n"), \
         patch("pipeline.orchestrator.fix_code", return_value="import subprocess\n"), \
         patch("pipeline.orchestrator.save_code", return_value=Path("generated/safetydemo_client.py")), \
         patch("pipeline.orchestrator.validate", return_value=[CheckResult(check="forbidden_ops", status="fail", detail="subprocess")]), \
         patch("pipeline.orchestrator.run_in_sandbox") as mock_sandbox:
        res = run_pipeline(url="https://example.com")

    assert res["status"] == "failed"
    assert "identical code twice" in res["error"]
    assert len(res["attempts"]) == 1
    assert mock_sandbox.call_count == 0
    Path("generated/safetydemo_client.py").unlink(missing_ok=True)


def test_rejects_bad_code_samples() -> None:
    spec = Spec(base_url="https://api.example.com")
    for snippet in (
        "requests.post('https://api.example.com/users')\n",
        "headers = {'Authorization': 'Bearer hardcodedtoken12345'}\n",
        "import subprocess\n",
    ):
        checks = validate(snippet, spec)
        assert any(c.status == "fail" for c in checks), f"Expected fail for: {snippet}"


def test_ensure_mock_server_unreachable_returns_clear_error() -> None:
    ok, msg = ensure_mock_server("http://127.0.0.1:59997")
    assert ok is False
    assert "Mock server is not running" in msg


def test_sandbox_enforces_timeout_and_get_only_requests() -> None:
    mock_proc = MagicMock(returncode=0)
    mock_proc.communicate.return_value = ('{"users_count": 25, "events_count": 60}', "retry 429 500")
    mock_stats = MagicMock(status_code=200)
    mock_stats.json.return_value = {
        "users_served": 25,
        "usage_served": 60,
        "requests": [{"method": "POST", "path": "/users"}],
    }

    with patch("pipeline.sandbox.ensure_mock_server", return_value=(True, "ok")), \
         patch("pipeline.sandbox.requests.post"), \
         patch("pipeline.sandbox.requests.get", return_value=mock_stats), \
         patch("pipeline.sandbox.subprocess.Popen", return_value=mock_proc) as mock_popen:
        res = run_in_sandbox("templates/client_template.py")

    assert mock_popen.call_args.kwargs["env"]["API_TOKEN"] == MOCK_API_TOKEN
    assert mock_popen.call_args.kwargs["env"]["BASE_URL"] == MOCK_BASE_URL
    assert all(not r.passed and "Non-GET" in r.detail for r in res)


def test_template_passes_all_three_sandbox_scenarios_live() -> None:
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "mock_server.server:app", "--host", "127.0.0.1", "--port", "18002"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(30):
            try:
                if requests.get("http://127.0.0.1:18002/__stats", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                time.sleep(0.2)

        spec = Spec.model_validate(
            {
                "app_name": "TemplateVerify",
                "base_url": "http://127.0.0.1:18002",
                "auth": {"type": "bearer_token", "header": "Authorization"},
                "endpoints": {
                    "current_user": {"method": "GET", "path": "/users/me"},
                    "list_users": {"method": "GET", "path": "/organization_memberships", "response_items_key": "collection"},
                    "list_usage": {"method": "GET", "path": "/scheduled_events", "response_items_key": "collection"},
                },
                "pagination": {
                    "style": "page_token",
                    "param_names": {"token": "page_token", "limit": "count"},
                    "next_token_path": "pagination.next_page_token",
                },
            }
        )
        res = run_in_sandbox("templates/client_template.py", spec=spec, base_url="http://127.0.0.1:18002")
        assert len(res) == 3
        assert all(r.passed for r in res), res
        assert all(r.exit_code == 0 for r in res)
    finally:
        srv.kill()
        srv.wait()
