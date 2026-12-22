"""Streamlit web application entry point for AI Integration Builder."""

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from pipeline import llm, orchestrator
from pipeline.models import GenerationOptions

STAGE_LABELS = {
    "ingest": "Reading docs...",
    "trim": "Trimming docs...",
    "extract_spec": "Extracting spec...",
    "generate_code": "Generating code...",
    "fix_code": "Fixing code...",
    "validate": "Validating...",
    "sandbox": "Sandbox testing...",
}


def _init_state() -> None:
    """Initialize required keys in st.session_state."""
    st.session_state.setdefault("app_status", "Draft")
    st.session_state.setdefault("result", None)
    st.session_state.setdefault("spec_text", "")
    st.session_state.setdefault("audit_log", [])
    st.session_state.setdefault("gen_options", GenerationOptions().model_dump())
    if "llm_connection" not in st.session_state:
        st.session_state.llm_connection = llm.check_connection()


def _log_audit(action: str, result: str) -> None:
    """Append an entry to the session audit log."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    st.session_state.audit_log.append({"Time": now, "Action": action, "Result": result})


def _apply_pipeline_result(res: dict[str, Any], action_label: str) -> None:
    """Store pipeline result, update status, and record audit entries."""
    st.session_state.result = res
    if res.get("spec") is not None:
        st.session_state.pending_spec_text = json.dumps(res["spec"], indent=2)

    if res.get("status") == "sandbox_passed":
        st.session_state.app_status = "Sandbox passed"
    elif res.get("code"):
        st.session_state.app_status = "Generated"

    _log_audit(action_label, "Passed" if res.get("code") else "Failed")
    attempts = res.get("attempts", [])
    if attempts and attempts[-1].get("sandbox"):
        passed = all(s.get("passed") for s in attempts[-1]["sandbox"])
        _log_audit("Sandbox run", "Passed" if passed else "Failed")


def _latest_attempt() -> dict[str, Any] | None:
    """Return the most recent validation/sandbox attempt dict, if any."""
    res = st.session_state.result
    if not res or not res.get("attempts"):
        return None
    return res["attempts"][-1]


def _render_source_tab(can_generate: bool = True) -> None:
    """Render Tab 1: Source input, Ask checkboxes, and pipeline execution."""
    url = st.text_input("API documentation URL", value="", placeholder="https://api.example.com/docs")
    uploaded = st.file_uploader("Or upload an OpenAPI file", type=["json", "yaml", "yml"])

    st.caption("Components to generate:")
    c1, c2 = st.columns(2)
    with c1:
        api_client = st.checkbox("API client", value=True)
        auth_setup = st.checkbox("Auth setup", value=True)
        users_ret = st.checkbox("Users retrieval", value=True)
        usage_ret = st.checkbox("Usage retrieval", value=True)
    with c2:
        err_handle = st.checkbox("Error handling", value=True)
        pagination = st.checkbox("Pagination", value=True)
        logging_opt = st.checkbox("Logging", value=True)

    extra = st.text_input("Extra instructions", value="", placeholder="e.g. usage means events in the last 30 days")
    opts = GenerationOptions(
        api_client=api_client,
        auth_setup=auth_setup,
        users_retrieval=users_ret,
        usage_retrieval=usage_ret,
        error_handling=err_handle,
        pagination=pagination,
        logging=logging_opt,
        extra_instructions=extra,
    )
    st.session_state.gen_options = opts.model_dump()

    if st.button("Generate integration", disabled=not can_generate):
        openapi_bytes = uploaded.getvalue() if uploaded is not None else None
        target_url = None if openapi_bytes is not None else (url.strip() or None)

        with st.status("Working...", expanded=True) as status_box:
            attempt_label = {"val": "1/3"}

            def on_progress(stage: str) -> None:
                if stage.startswith("attempt:"):
                    attempt_label["val"] = stage.split(":", 1)[1]
                    return
                base = STAGE_LABELS.get(stage, f"Running {stage}...")
                if stage in ("generate_code", "fix_code", "validate", "sandbox"):
                    status_box.update(label=f"Attempt {attempt_label['val']} - {base}")
                else:
                    status_box.update(label=base)

            res = orchestrator.run_pipeline(url=target_url, openapi_bytes=openapi_bytes, options=opts, progress=on_progress)
            _apply_pipeline_result(res, "Generate integration")
            status_box.update(
                label="Completed" if res.get("status") == "sandbox_passed" else "Failed",
                state="complete" if res.get("status") == "sandbox_passed" else "error",
            )

        if res.get("error"):
            st.error(f"Pipeline could not complete: {res['error']}")


def _render_spec_tab() -> None:
    """Render Tab 2: Usage note, required credentials, editable spec JSON, and regeneration."""
    res = st.session_state.result
    if not res or res.get("spec") is None:
        st.info("No specification extracted yet. Run generation in the Source tab first.")
        return

    spec = res["spec"]
    if spec.get("usage_meaning"):
        st.info(f"Usage meaning: {spec['usage_meaning']}")
    creds = ((spec.get("auth") or {}).get("required_credentials")) or []
    if creds:
        st.caption(f"Required credentials: {', '.join(creds)}")

    if "pending_spec_text" in st.session_state:
        st.session_state.spec_text = st.session_state.pop("pending_spec_text")
    st.text_area("Specification JSON", key="spec_text", height=320)
    if st.button("Regenerate code from this spec"):
        try:
            edited_spec = json.loads(st.session_state.spec_text)
        except json.JSONDecodeError as exc:
            st.error(f"Invalid JSON in specification: {exc}")
            return

        with st.status("Working...", expanded=True) as status_box:
            attempt_label = {"val": "1/3"}

            def on_progress(stage: str) -> None:
                if stage.startswith("attempt:"):
                    attempt_label["val"] = stage.split(":", 1)[1]
                    return
                base = STAGE_LABELS.get(stage, f"Running {stage}...")
                if stage in ("generate_code", "fix_code", "validate", "sandbox"):
                    status_box.update(label=f"Attempt {attempt_label['val']} - {base}")
                else:
                    status_box.update(label=base)

            new_res = orchestrator.regenerate_from_spec(
                edited_spec,
                options=st.session_state.gen_options,
                progress=on_progress,
            )
            _apply_pipeline_result(new_res, "Regenerate from spec")
            state = "complete" if new_res.get("status") == "sandbox_passed" else "error"
            status_box.update(label="Completed" if state == "complete" else "Failed", state=state)

        if new_res.get("error"):
            st.error(f"Regeneration failed: {new_res['error']}")


def _render_code_tab() -> None:
    """Render Tab 3: Generated Python code, safety checks, and download."""
    res = st.session_state.result
    if not res or not res.get("code"):
        st.info("No code generated yet. Run generation in the Source tab first.")
        return

    st.code(res["code"], language="python")
    attempt = _latest_attempt()
    if attempt and attempt.get("validation"):
        rows = [{"Check": c["check"], "Status": c["status"], "Detail": c["detail"]} for c in attempt["validation"]]
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

    filename = Path(res["path"]).name if res.get("path") else "client.py"
    st.download_button(label="Download client .py", data=res["code"], file_name=filename, mime="text/x-python")


def _render_preview_tables(users_preview: list[dict[str, Any]], usage_preview: list[dict[str, Any]]) -> None:
    """Render normalized User and UsageRecord preview tables."""
    if users_preview:
        st.caption("Normalized users preview (first 5)")
        st.dataframe(pd.DataFrame(users_preview[:5]), width="stretch", hide_index=True)
    if usage_preview:
        st.caption("Normalized usage preview (first 5)")
        st.dataframe(pd.DataFrame(usage_preview[:5]), width="stretch", hide_index=True)


def _render_production_block(res: dict[str, Any]) -> None:
    """Render the gated production execution section inside Tab 4."""
    st.subheader("Production")
    reviewed = st.checkbox("I have reviewed the generated code", key="code_reviewed")
    if res.get("status") != "sandbox_passed":
        st.info("Production run is locked until all sandbox scenarios pass.")
        return
    if not reviewed:
        st.info("Production run is locked until you confirm you have reviewed the generated code.")
        return

    api_token = st.text_input("API token", type="password")
    dry_run = st.toggle("Dry run", value=True)
    max_requests = int(st.number_input("Max requests", min_value=1, max_value=1000, value=200))
    confirmed = True if dry_run else st.checkbox("Confirm live production execution", key="confirm_live_run")

    if st.button("Run in production"):
        if not dry_run and not confirmed:
            st.error("Please tick the confirmation checkbox before a live production run.")
            return

        st.session_state.app_status = "Approved"
        _log_audit("Approval", "Approved")

        spec = res.get("spec") or {}
        base_url = (spec.get("base_url") or "").rstrip("/")
        endpoints = spec.get("endpoints") or {}

        if dry_run:
            planned = [
                f"{ep['method']} {base_url}{ep['path']}"
                for ep in endpoints.values()
                if isinstance(ep, dict) and ep.get("path")
            ]
            st.write("Planned requests (dry run):")
            st.code("\n".join(planned) if planned else "No endpoints defined in spec.")
            _log_audit("Production run (dry run)", f"{len(planned)} requests planned")
            return

        if not api_token:
            st.error("Please enter an API token for live execution.")
            return
        if not res.get("path"):
            st.error("No generated client file path available.")
            return

        env = os.environ.copy()
        env["BASE_URL"] = base_url
        env["API_TOKEN"] = api_token
        env["MAX_REQUESTS"] = str(max_requests)
        proc = subprocess.run([sys.executable, res["path"]], capture_output=True, text=True, timeout=60, env=env)
        if proc.returncode == 0:
            try:
                summary = json.loads(proc.stdout.strip().splitlines()[-1])
                _render_preview_tables(summary.get("users_preview", []), summary.get("usage_preview", []))
            except Exception:
                pass
            if proc.stderr:
                st.text(proc.stderr)
            _log_audit("Production run", "Success")
        else:
            st.error(f"Production run failed (exit code {proc.returncode}).")
            if proc.stderr:
                st.code(proc.stderr)
            _log_audit("Production run", "Failed")


def _render_run_tab() -> None:
    """Render Tab 4: Sandbox results, normalized previews, production controls, and audit log."""
    res = st.session_state.result
    attempt = _latest_attempt()

    if not res or not attempt:
        st.info("No sandbox results yet. Run generation in the Source tab first.")
    else:
        st.caption(f"Attempts used: {len(res.get('attempts', []))}/3")
        if res.get("status") == "failed":
            failed_val = [c for c in attempt.get("validation", []) if c.get("status") == "fail"]
            failed_sb = [s for s in attempt.get("sandbox", []) if not s.get("passed")]
            if failed_val or failed_sb:
                lines = [f"- Validation ({c['check']}): {c['detail']}" for c in failed_val]
                lines.extend(f"- Sandbox ({s['name']}): {s['detail']}" for s in failed_sb)
                st.error("Last attempt failures:\n" + "\n".join(lines))

        scenarios = attempt.get("sandbox", [])
        if scenarios:
            rows = [{"Scenario": s["name"], "Result": "Pass" if s["passed"] else "Fail", "Detail": s["detail"]} for s in scenarios]
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

            normal = next((s for s in scenarios if s.get("name") == "normal"), scenarios[0])
            _render_preview_tables(normal.get("users_preview", []), normal.get("usage_preview", []))

            for s in scenarios:
                with st.expander(f"Logs: {s['name']}"):
                    st.text(s.get("logs") or "No logs captured.")

        _render_production_block(res)

    st.subheader("Audit log")
    if st.session_state.audit_log:
        st.dataframe(pd.DataFrame(st.session_state.audit_log), width="stretch", hide_index=True)
    else:
        st.caption("No actions recorded yet.")


def main() -> None:
    """Configure and render the Streamlit application."""
    load_dotenv()
    st.set_page_config(page_title="AI Integration Builder", layout="centered")
    _init_state()

    st.title("AI Integration Builder")
    st.write("Generate, validate, and test API client integrations from docs or OpenAPI specs.")
    model_name = os.environ.get("OPENROUTER_MODEL", "").strip() or "Not configured"
    conn_ok, conn_msg = st.session_state.llm_connection
    st.caption(f"Model: {model_name} | LLM: {conn_msg} | Status: {st.session_state.app_status}")

    if not conn_ok:
        st.error(conn_msg)

    tab_source, tab_spec, tab_code, tab_run = st.tabs(["1. Source", "2. Spec", "3. Code", "4. Run"])
    with tab_source:
        _render_source_tab(can_generate=conn_ok)
    with tab_spec:
        _render_spec_tab()
    with tab_code:
        _render_code_tab()
    with tab_run:
        _render_run_tab()


if __name__ == "__main__":
    main()
