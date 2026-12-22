"""Headless Streamlit frontend tests using AppTest."""

import json
import re
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")

GENERATED_RESULT = {
    "spec": {
        "app_name": "Calendly",
        "base_url": "https://api.calendly.com",
        "endpoints": {
            "current_user": {"method": "GET", "path": "/users/me"},
            "list_users": {"method": "GET", "path": "/organization_memberships"},
            "list_usage": {"method": "GET", "path": "/scheduled_events"},
        },
    },
    "code": "class ApiClient:\n    pass\n",
    "path": "generated/calendly_client.py",
    "attempts": [
        {
            "validation": [
                {"check": "syntax", "status": "pass", "detail": "Valid Python syntax."},
            ],
            "sandbox": [
                {"name": "normal", "passed": False, "logs": "exit 1", "detail": "Failed"},
                {"name": "rate_limit", "passed": False, "logs": "exit 1", "detail": "Failed"},
                {"name": "server_error", "passed": False, "logs": "exit 1", "detail": "Failed"},
            ],
        }
    ],
    "status": "failed",
    "error": "Sandbox checks failed.",
}

PASSED_RESULT = {
    **GENERATED_RESULT,
    "attempts": [
        {
            "validation": [
                {"check": "syntax", "status": "pass", "detail": "Valid Python syntax."},
            ],
            "sandbox": [
                {"name": "normal", "passed": True, "logs": "25 users 60 events", "detail": "OK"},
                {"name": "rate_limit", "passed": True, "logs": "retry 429", "detail": "OK"},
                {"name": "server_error", "passed": True, "logs": "retry 500", "detail": "OK"},
            ],
        }
    ],
    "status": "sandbox_passed",
    "error": None,
}


def test_app_empty_state_and_layout() -> None:
    at = AppTest.from_file(APP_PATH, default_timeout=30)
    with patch("pipeline.llm.check_connection", return_value=(False, "OpenRouter API key is missing.")):
        at.run()

    assert not at.exception
    assert len(at.tabs) == 4
    assert [t.label for t in at.tabs] == ["1. Source", "2. Spec", "3. Code", "4. Run"]
    assert at.session_state["app_status"] == "Draft"
    assert len(at.sidebar) == 0
    assert any("Status: Draft" in c.value for c in at.caption)
    assert any("OpenRouter API key is missing" in e.value for e in at.error)
    gen_btn = [b for b in at.button if b.label == "Generate integration"][0]
    assert gen_btn.disabled is True
    assert len(at.checkbox) == 7  # 7 Ask checkboxes all ticked by default
    assert all(cb.value is True for cb in at.checkbox)
    assert len(at.info) >= 3  # Empty states in Spec, Code, Run


def test_app_full_flow_status_progression_and_gates() -> None:
    at = AppTest.from_file(APP_PATH, default_timeout=30)
    with patch("pipeline.llm.check_connection", return_value=(True, "Connected (OK)")):
        at.run()

    # 1. Generate -> Generated (sandbox failed)
    gen_btn = [b for b in at.button if b.label == "Generate integration"][0]
    with patch("pipeline.orchestrator.run_pipeline", return_value=GENERATED_RESULT):
        gen_btn.click().run()
    assert at.session_state["app_status"] == "Generated"
    assert len(at.error) >= 1
    assert any("locked until all sandbox scenarios pass" in i.value for i in at.info)

    # 2. Generate -> Sandbox passed
    gen_btn = [b for b in at.button if b.label == "Generate integration"][0]
    with patch("pipeline.orchestrator.run_pipeline", return_value=PASSED_RESULT):
        gen_btn.click().run()
    assert at.session_state["app_status"] == "Sandbox passed"
    assert len(at.code) >= 1
    assert len(at.dataframe) >= 3  # validation table, sandbox table, audit log

    # 3. Regenerate from edited spec
    edited = dict(PASSED_RESULT["spec"], app_name="CalendlyEdited")
    at.text_area(key="spec_text").set_value(json.dumps(edited, indent=2))
    regen_btn = [b for b in at.button if b.label == "Regenerate code from this spec"][0]
    with patch("pipeline.orchestrator.regenerate_from_spec", return_value=PASSED_RESULT) as mock_regen:
        regen_btn.click().run()
    mock_regen.assert_called_once()
    assert mock_regen.call_args.args[0]["app_name"] == "CalendlyEdited"

    # 4. Production locked until review checkbox is ticked
    assert any("confirm you have reviewed" in i.value for i in at.info)
    at.checkbox(key="code_reviewed").check().run()

    # Now unlocked: password input, Dry run default ON, Run in production button
    token_inputs = [ti for ti in at.text_input if ti.label == "API token"]
    assert len(token_inputs) == 1
    assert token_inputs[0].proto.type == 1  # PASSWORD
    assert at.toggle[0].label == "Dry run" and at.toggle[0].value is True

    secret_token = "super-secret-live-token-999"
    token_inputs[0].set_value(secret_token)
    run_prod_btn = [b for b in at.button if b.label == "Run in production"][0]
    run_prod_btn.click().run()

    assert at.session_state["app_status"] == "Approved"
    audit_actions = [row["Action"] for row in at.session_state["audit_log"]]
    assert "Generate integration" in audit_actions
    assert "Regenerate from spec" in audit_actions
    assert "Sandbox run" in audit_actions
    assert "Approval" in audit_actions
    assert "Production run (dry run)" in audit_actions

    # Confirm secret token never leaked into session_state or audit log
    serialized_state = json.dumps(
        {
            "app_status": at.session_state["app_status"],
            "audit_log": at.session_state["audit_log"],
            "spec_text": at.session_state["spec_text"],
        }
    )
    assert secret_token not in serialized_state


def test_app_source_has_no_emojis_or_sidebar() -> None:
    src = Path(APP_PATH).read_text(encoding="utf-8")
    assert "st.sidebar" not in src
    assert 'layout="centered"' in src
    # No non-ASCII emoji characters
    assert not re.search(r"[\U0001F300-\U0001FAFF]", src)
