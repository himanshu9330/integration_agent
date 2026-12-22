"""Generated code validation module (syntax and static checks)."""

import ast
import re
from urllib.parse import urlparse

try:
    from pyflakes import api as pyflakes_api
except ImportError:  # pragma: no cover
    pyflakes_api = None

from pipeline.models import CheckResult, Spec

FORBIDDEN_MODULES = {"subprocess", "socket"}
FORBIDDEN_CALLS = {"eval", "exec"}
FORBIDDEN_HTTP_METHODS = {"post", "put", "patch", "delete"}
WRITE_MODES = set("wax+")


class _PyflakesReporter:
    """Collect pyflakes messages into a list."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def unexpectedError(self, filename: str, msg: str) -> None:
        self.messages.append(f"{filename}: {msg}")

    def syntaxError(self, filename: str, msg: str, lineno: int, offset: int, text: str) -> None:
        self.messages.append(f"{filename}:{lineno}:{offset}: {msg}")

    def flake(self, message: object) -> None:
        self.messages.append(str(message))


def _is_secret_like(value: str) -> bool:
    """Return True if a string literal looks like a hardcoded token or Bearer credential."""
    if re.match(r"^Bearer\s+\S+$", value, flags=re.IGNORECASE):
        return True
    if re.fullmatch(r"[A-Za-z0-9_+/=-]{24,}", value):
        has_alpha = any(c.isalpha() for c in value)
        has_digit = any(c.isdigit() for c in value)
        if has_alpha and has_digit:
            return True
    return False


def _check_forbidden_ast(tree: ast.AST) -> list[str]:
    """Detect forbidden imports, dangerous builtins, and write-mode file opens."""
    issues: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in FORBIDDEN_MODULES:
                    issues.append(f"Forbidden import '{alias.name}' at line {node.lineno}")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod in FORBIDDEN_MODULES:
                issues.append(f"Forbidden import from '{node.module}' at line {node.lineno}")
            elif mod == "os" and any(a.name == "system" for a in node.names):
                issues.append(f"Forbidden import 'os.system' at line {node.lineno}")
            elif mod == "shutil" and any(a.name == "rmtree" for a in node.names):
                issues.append(f"Forbidden import 'shutil.rmtree' at line {node.lineno}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id in FORBIDDEN_CALLS:
                    issues.append(f"Forbidden call '{node.func.id}()' at line {node.lineno}")
                elif node.func.id == "open":
                    mode_val = None
                    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                        mode_val = node.args[1].value
                    for kw in node.keywords:
                        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                            mode_val = kw.value.value
                    if isinstance(mode_val, str) and any(ch in WRITE_MODES for ch in mode_val):
                        issues.append(f"Forbidden write-mode open('{mode_val}') at line {node.lineno}")
            elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                target = f"{node.func.value.id}.{node.func.attr}"
                if target in {"os.system", "shutil.rmtree"} or node.func.value.id in FORBIDDEN_MODULES:
                    issues.append(f"Forbidden call '{target}()' at line {node.lineno}")

    return issues


def _check_http_methods(tree: ast.AST) -> list[str]:
    """Detect any non-GET HTTP method calls on requests or a session (allowing OAuth token POST)."""
    issues: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in FORBIDDEN_HTTP_METHODS:
                # Allow OAuth2 token exchange POST(token_url, ...) inside _fetch_oauth_token
                if (
                    node.func.attr == "post"
                    and node.args
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id == "token_url"
                ):
                    continue
                issues.append(f"Forbidden HTTP method '.{node.func.attr}()' at line {node.lineno}")
            elif node.func.attr == "request":
                method_arg = None
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    method_arg = node.args[0].value
                for kw in node.keywords:
                    if kw.arg == "method" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        method_arg = kw.value.value
                if method_arg and method_arg.strip().upper() != "GET":
                    issues.append(f"Forbidden HTTP method '.request({method_arg!r})' at line {node.lineno}")
    return issues


def _check_secrets_and_urls(tree: ast.AST, spec: Spec) -> tuple[list[str], list[str]]:
    """Scan string literals for hardcoded secrets and unexpected URL domains."""
    secret_issues: list[str] = []
    url_warnings: list[str] = []

    allowed_domains: set[str] = set()
    if spec.base_url:
        parsed_base = urlparse(spec.base_url)
        if parsed_base.netloc:
            allowed_domains.add(parsed_base.netloc.lower())
    if spec.auth and spec.auth.token_url:
        parsed_token = urlparse(spec.auth.token_url)
        if parsed_token.netloc:
            allowed_domains.add(parsed_token.netloc.lower())

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if _is_secret_like(val):
                secret_issues.append(f"Potential hardcoded secret literal at line {node.lineno}")
            if val.startswith(("http://", "https://")) and allowed_domains:
                domain = urlparse(val).netloc.lower()
                if domain and domain not in allowed_domains:
                    url_warnings.append(
                        f"URL domain '{domain}' at line {node.lineno} differs from spec base_url"
                    )
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            if isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
                if node.left.value.strip().lower() == "bearer" and isinstance(node.right, ast.Constant):
                    if isinstance(node.right.value, str) and node.right.value.strip():
                        secret_issues.append(f"Hardcoded Bearer token concatenation at line {node.lineno}")

    return secret_issues, url_warnings


def validate(code: str, spec: Spec) -> list[CheckResult]:
    """Run static validation checks on generated client code against a Spec."""
    results: list[CheckResult] = []

    # 1. Syntax check
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        results.append(
            CheckResult(
                check="syntax",
                status="fail",
                detail=f"SyntaxError at line {exc.lineno}: {exc.msg}",
            )
        )
        return results

    results.append(CheckResult(check="syntax", status="pass", detail="Valid Python syntax."))

    # 2. Forbidden imports / calls
    forbidden = _check_forbidden_ast(tree)
    results.append(
        CheckResult(
            check="forbidden_ops",
            status="fail" if forbidden else "pass",
            detail="; ".join(forbidden) if forbidden else "No forbidden imports or calls found.",
        )
    )

    # 3. HTTP methods
    http_issues = _check_http_methods(tree)
    results.append(
        CheckResult(
            check="http_methods",
            status="fail" if http_issues else "pass",
            detail="; ".join(http_issues) if http_issues else "Only GET HTTP methods used.",
        )
    )

    # 4 & 5. Secrets and URL domains
    secret_issues, url_warnings = _check_secrets_and_urls(tree, spec)
    results.append(
        CheckResult(
            check="hardcoded_secrets",
            status="fail" if secret_issues else "pass",
            detail="; ".join(secret_issues) if secret_issues else "No hardcoded secrets detected.",
        )
    )
    results.append(
        CheckResult(
            check="url_domains",
            status="warn" if url_warnings else "pass",
            detail="; ".join(url_warnings) if url_warnings else "All URL literals match spec domain.",
        )
    )

    # 6. pyflakes warnings (undefined names are fatal)
    if pyflakes_api is None:
        results.append(
            CheckResult(
                check="pyflakes",
                status="warn",
                detail="pyflakes is not installed in the current environment.",
            )
        )
    else:
        reporter = _PyflakesReporter()
        pyflakes_api.check(code, "<generated>", reporter=reporter)
        has_undefined = any("undefined name" in m for m in reporter.messages)
        results.append(
            CheckResult(
                check="pyflakes",
                status="fail" if has_undefined else ("warn" if reporter.messages else "pass"),
                detail="; ".join(reporter.messages) if reporter.messages else "No pyflakes warnings.",
            )
        )

    # 7. Structure & presence checks: ApiClient/main, retry, pagination, logging
    missing_structure: list[str] = []
    if "class ApiClient" not in code:
        missing_structure.append("class ApiClient")
    if "def main" not in code:
        missing_structure.append("def main")
    if missing_structure:
        results.append(
            CheckResult(
                check="structure",
                status="fail",
                detail=f"Generated file is not a complete client (missing: {', '.join(missing_structure)}).",
            )
        )

    lower_code = code.lower()
    missing: list[str] = []
    if not ("429" in code and ("retry-after" in lower_code or "backoff" in lower_code or "sleep" in lower_code)):
        missing.append("retry/backoff logic")
    if "def paginate" not in code and "page_token" not in lower_code and "next_token" not in lower_code:
        missing.append("pagination logic")
    if "logging" not in code:
        missing.append("logging usage")

    results.append(
        CheckResult(
            check="required_features",
            status="warn" if missing else "pass",
            detail=f"Missing: {', '.join(missing)}" if missing else "Retry, pagination, and logging present.",
        )
    )

    return results
