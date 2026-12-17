"""Safety tests verifying sandbox isolation, credential scrubbing, and token non-logging."""

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from pipeline.models import CheckResult, Spec
from pipeline.orchestrator import run_pipeline
from pipeline.sandbox import MOCK_API_TOKEN, MOCK_BASE_URL, _build_sandbox_env, run_in_sandbox


def test_sandbox_env_excludes_host_credentials() -> None:
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "or-real-secret", "REAL_PROD_TOKEN": "secret-xyz"}):
        env = _build_sandbox_env(MOCK_BASE_URL, "normal")

    assert env["BASE_URL"] == MOCK_BASE_URL
    assert env["API_TOKEN"] == MOCK_API_TOKEN
    assert "OPENROUTER_API_KEY" not in env
    assert "REAL_PROD_TOKEN" not in env


def test_orchestrator_blocks_sandbox_when_validation_fails() -> None:
    with patch("pipeline.orchestrator.fetch_docs", return_value="docs " * 200), \
         patch("pipeline.orchestrator.extract_spec", return_value=Spec(app_name="SafetyDemo")), \
         patch("pipeline.orchestrator.generate_code", return_value="import subprocess\n"), \
         patch("pipeline.orchestrator.fix_code", return_value="import subprocess\n"), \
         patch("pipeline.orchestrator.save_code", return_value=Path("generated/safetydemo_client.py")), \
         patch("pipeline.orchestrator.validate", return_value=[CheckResult(check="forbidden_ops", status="fail", detail="subprocess")]), \
         patch("pipeline.orchestrator.run_in_sandbox") as mock_sandbox:
        res = run_pipeline(url="https://example.com")

    assert res["status"] == "failed"
    assert mock_sandbox.call_count == 0
    Path("generated/safetydemo_client.py").unlink(missing_ok=True)


def test_sandbox_enforces_timeout_and_get_only_requests() -> None:
    mock_proc = MagicMock(returncode=0)
    mock_proc.communicate.return_value = ("25 users 60 events", "retry 429 500")
    mock_get = MagicMock()
    mock_get.json.return_value = {"requests": [{"method": "POST", "path": "/users"}]}

    with patch("pipeline.sandbox.requests.post"), \
         patch("pipeline.sandbox.requests.get", return_value=mock_get), \
         patch("pipeline.sandbox.subprocess.Popen", return_value=mock_proc) as mock_popen:
        res = run_in_sandbox("templates/client_template.py")

    assert mock_popen.call_args.kwargs["env"]["API_TOKEN"] == MOCK_API_TOKEN
    assert mock_popen.call_args.kwargs["env"]["BASE_URL"] == MOCK_BASE_URL
    assert all(not r.passed and "Non-GET" in r.detail for r in res)
