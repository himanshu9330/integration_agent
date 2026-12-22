"""Unit tests for pipeline.validate."""

from pathlib import Path

from pipeline.models import Spec
from pipeline.validate import validate

SPEC = Spec(base_url="https://api.calendly.com")


def _status_map(code: str) -> dict[str, str]:
    return {c.check: c.status for c in validate(code, SPEC)}


def test_validate_catches_syntax_error() -> None:
    statuses = _status_map("def broken(:\n    pass\n")
    assert statuses["syntax"] == "fail"


def test_validate_catches_json_as_python_and_missing_structure() -> None:
    statuses = _status_map('{\n  "response_items_key": null\n}\n')
    assert statuses["pyflakes"] == "fail"
    assert statuses["structure"] == "fail"


def test_validate_catches_forbidden_ops() -> None:
    for snippet in (
        "import subprocess\n",
        "eval('1+1')\n",
        "exec('x=1')\n",
        "import os\nos.system('whoami')\n",
        "open('out.txt', 'w')\n",
    ):
        statuses = _status_map(snippet)
        assert statuses["forbidden_ops"] == "fail", f"Expected fail for: {snippet}"


def test_validate_catches_non_get_http_methods() -> None:
    for snippet in (
        "requests.post('https://api.calendly.com/users')\n",
        "session.delete('https://api.calendly.com/users/1')\n",
    ):
        statuses = _status_map(snippet)
        assert statuses["http_methods"] == "fail", f"Expected fail for: {snippet}"


def test_validate_catches_hardcoded_token_and_warns_foreign_domain() -> None:
    code = (
        "headers = {'Authorization': 'Bearer supersecret123'}\n"
        "url = 'https://evil.example.org/data'\n"
    )
    statuses = _status_map(code)
    assert statuses["hardcoded_secrets"] == "fail"
    assert statuses["url_domains"] == "warn"


def test_validate_passes_clean_template_code() -> None:
    template_path = Path(__file__).resolve().parent.parent / "templates" / "client_template.py"
    code = template_path.read_text(encoding="utf-8")
    results = validate(code, SPEC)
    assert all(r.status == "pass" for r in results), results
