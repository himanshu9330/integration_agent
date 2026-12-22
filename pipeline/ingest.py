"""Document and API specification ingestion module."""

import json
import logging
import os
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
import yaml
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

TRIM_KEYWORDS = (
    "auth",
    "token",
    "oauth",
    "users",
    "members",
    "organization membership",
    "accounts",
    "usage",
    "activity",
    "events",
    "scheduled event",
    "logs",
    "pagination",
    "page_token",
    "rate limit",
    "429",
)
DEFAULT_MAX_INPUT_CHARS = 30000
COMMON_OPENAPI_PATHS = (
    "/openapi.json",
    "/swagger.json",
    "/api-docs",
    "/openapi.yaml",
    "/openapi.yml",
    "/v3/api-docs",
)
MAX_DOC_PAGES = 10


def _clean_html(html: str) -> tuple[str, BeautifulSoup]:
    """Strip boilerplate tags from HTML and return cleaned text plus BeautifulSoup."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()

    raw_text = soup.get_text(separator="\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw_text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned, soup


def _http_get(url: str) -> requests.Response:
    """Perform a GET request with standard headers and clear network errors."""
    headers = {"User-Agent": USER_AGENT}
    try:
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()
        return response
    except requests.exceptions.Timeout as exc:
        raise RuntimeError(f"Request timed out after 15 seconds while fetching {url}") from exc
    except requests.exceptions.ConnectionError as exc:
        raise RuntimeError(f"Failed to connect to {url}: {exc}") from exc
    except requests.exceptions.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "unknown"
        raise RuntimeError(f"HTTP error {status} while fetching {url}: {exc}") from exc
    except requests.exceptions.RequestException as exc:
        raise RuntimeError(f"Network error while fetching {url}: {exc}") from exc


def _discover_openapi_from_llms_txt(base_url: str) -> list[str]:
    """Probe /llms.txt along the URL's path hierarchy for OpenAPI spec URLs."""
    parsed = urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path_parts = [p for p in parsed.path.split("/") if p]
    llms_urls: list[str] = []
    for i in range(len(path_parts), -1, -1):
        prefix = "/" + "/".join(path_parts[:i]) if i > 0 else ""
        llms_urls.append(f"{origin}{prefix}/llms.txt")
    found: list[str] = []
    seen_llms: set[str] = set()
    for lurl in llms_urls:
        if lurl in seen_llms:
            continue
        seen_llms.add(lurl)
        try:
            resp = requests.get(lurl, headers={"User-Agent": USER_AGENT}, timeout=6)
            if resp.status_code != 200 or "html" in resp.headers.get("Content-Type", "").lower():
                continue
            for match in re.findall(r"https?://[^\s\)\]>\"']+", resp.text):
                lower = match.lower()
                if any(ext in lower for ext in (".yaml", ".yml", ".json", "openapi", "swagger")):
                    if match not in found:
                        found.append(match)
        except Exception:
            continue
    return found


def _try_openapi_fallback(base_url: str, soup: BeautifulSoup) -> str | None:
    """Try OpenAPI links on the page, /llms.txt references, and common OpenAPI paths."""
    parsed = urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    candidates: list[str] = []

    for tag in soup.find_all(["a", "link"], href=True):
        href = str(tag["href"]).strip()
        if any(tok in href.lower() for tok in ("openapi", "swagger", "api-docs")):
            candidates.append(urljoin(base_url, href))

    candidates.extend(_discover_openapi_from_llms_txt(base_url))

    for path in COMMON_OPENAPI_PATHS:
        candidates.append(urljoin(origin, path))

    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            resp = requests.get(candidate, headers={"User-Agent": USER_AGENT}, timeout=10)
            if resp.status_code != 200:
                continue
            summary = load_openapi(resp.content)
            if summary:
                logger.info("Discovered OpenAPI spec automatically at %s", candidate)
                return summary
        except Exception:
            continue
    return None


def _collect_same_prefix_links(base_url: str, soup: BeautifulSoup) -> list[str]:
    """Collect up to MAX_DOC_PAGES same-domain links under the same path prefix."""
    parsed_base = urlparse(base_url)
    base_prefix = parsed_base.path.rstrip("/")
    links: list[str] = []
    seen: set[str] = {base_url.split("#")[0]}

    for tag in soup.find_all("a", href=True):
        full_url = urljoin(base_url, str(tag["href"]).strip()).split("#")[0]
        parsed = urlparse(full_url)
        if parsed.netloc != parsed_base.netloc or parsed.scheme not in ("http", "https"):
            continue
        if base_prefix and not parsed.path.startswith(base_prefix):
            continue
        if full_url not in seen:
            seen.add(full_url)
            links.append(full_url)
            if len(links) >= MAX_DOC_PAGES - 1:
                break
    return links


def fetch_docs(url: str) -> str:
    """Fetch HTML documentation from a URL, following same-prefix pages or OpenAPI fallbacks."""
    logger.info("Fetching documentation from %s", url)
    response = _http_get(url)

    # Direct OpenAPI JSON/YAML URL support
    content_type = response.headers.get("Content-Type", "").lower()
    if "json" in content_type or "yaml" in content_type or url.lower().endswith((".json", ".yaml", ".yml")):
        try:
            return load_openapi(response.content)
        except ValueError:
            pass

    cleaned, soup = _clean_html(response.text)
    if len(cleaned) < 500:
        fallback = _try_openapi_fallback(url, soup)
        if fallback is not None:
            return fallback
        raise ValueError(
            "This page looks JavaScript-rendered. Please upload an OpenAPI file instead."
        )

    # If the page has no GET endpoint paths (or advertises /llms.txt),
    # try discovering an OpenAPI spec before falling back to HTML crawling.
    has_get_endpoints = bool(re.search(r"\bGET\s+/[a-zA-Z0-9_{}/-]+", cleaned))
    if "llms.txt" in cleaned.lower() or not has_get_endpoints:
        fallback = _try_openapi_fallback(url, soup)
        if fallback is not None:
            return fallback

    pages = [cleaned]
    for sub_url in _collect_same_prefix_links(url, soup):
        try:
            sub_resp = requests.get(sub_url, headers={"User-Agent": USER_AGENT}, timeout=8)
            if sub_resp.status_code == 200 and "html" in sub_resp.headers.get("Content-Type", "text/html").lower():
                sub_clean, _ = _clean_html(sub_resp.text)
                if len(sub_clean) >= 100:
                    pages.append(f"--- Page: {sub_url} ---\n{sub_clean}")
        except Exception:
            continue

    merged = "\n\n".join(pages)
    logger.info("Fetched %d characters across %d page(s)", len(merged), len(pages))
    return merged


def _resolve_ref(spec: dict[str, Any], obj: Any, seen: set[str] | None = None) -> Any:
    """Resolve local JSON Pointer $ref references within an OpenAPI spec."""
    if not isinstance(obj, dict) or "$ref" not in obj:
        return obj
    ref = obj["$ref"]
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return obj
    seen = seen or set()
    if ref in seen:
        return obj
    seen.add(ref)

    target: Any = spec
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and part in target:
            target = target[part]
        else:
            return obj
    return _resolve_ref(spec, target, seen)


def _extract_schema_keys(spec: dict[str, Any], schema: Any, depth: int = 0) -> list[str]:
    """Extract top-level (and one-level nested) property keys from a response schema."""
    if depth > 2:
        return []
    schema = _resolve_ref(spec, schema)
    if not isinstance(schema, dict):
        return []

    keys: list[str] = []
    if "properties" in schema and isinstance(schema["properties"], dict):
        for prop_name, prop_schema in schema["properties"].items():
            keys.append(str(prop_name))
            resolved_prop = _resolve_ref(spec, prop_schema)
            if isinstance(resolved_prop, dict) and resolved_prop.get("type") == "array":
                items = _resolve_ref(spec, resolved_prop.get("items"))
                if isinstance(items, dict) and isinstance(items.get("properties"), dict):
                    nested = list(items["properties"].keys())
                    keys.append(f"{prop_name}[].{{{', '.join(map(str, nested))}}}")
    elif "items" in schema:
        items_keys = _extract_schema_keys(spec, schema["items"], depth + 1)
        keys.extend(f"[].{k}" for k in items_keys)
    elif "allOf" in schema and isinstance(schema["allOf"], list):
        for sub in schema["allOf"]:
            keys.extend(_extract_schema_keys(spec, sub, depth + 1))

    return keys


def _extract_response_keys(spec: dict[str, Any], operation: dict[str, Any]) -> list[str]:
    """Extract response schema keys from the primary 2xx response of an operation."""
    responses = operation.get("responses")
    if not isinstance(responses, dict):
        return []

    target_resp = None
    for code in ("200", "201", 200, 201):
        if code in responses:
            target_resp = responses[code]
            break
    if target_resp is None:
        for code, resp in responses.items():
            if str(code).startswith("2"):
                target_resp = resp
                break

    target_resp = _resolve_ref(spec, target_resp)
    if not isinstance(target_resp, dict):
        return []

    content = target_resp.get("content")
    if isinstance(content, dict):
        json_content = content.get("application/json") or next(iter(content.values()), None)
        if isinstance(json_content, dict) and "schema" in json_content:
            return _extract_schema_keys(spec, json_content["schema"])

    if "schema" in target_resp:
        return _extract_schema_keys(spec, target_resp["schema"])

    return []


def load_openapi(file_bytes: bytes) -> str:
    """Parse an OpenAPI JSON or YAML file and return a compact text summary."""
    try:
        text = file_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("OpenAPI file must be UTF-8 encoded.") from exc

    spec: Any = None
    try:
        spec = json.loads(text)
    except json.JSONDecodeError:
        try:
            spec = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ValueError(f"Failed to parse OpenAPI file as JSON or YAML: {exc}") from exc

    if not isinstance(spec, dict) or ("paths" not in spec and "openapi" not in spec and "swagger" not in spec):
        raise ValueError("Invalid OpenAPI specification: missing required OpenAPI fields.")

    lines: list[str] = []

    info = spec.get("info", {})
    if isinstance(info, dict):
        title = info.get("title")
        version = info.get("version")
        if title:
            lines.append(f"Title: {title}" + (f" (v{version})" if version else ""))

    servers = spec.get("servers")
    if isinstance(servers, list) and servers:
        server_urls = [s.get("url", "") for s in servers if isinstance(s, dict) and s.get("url")]
        if server_urls:
            lines.append("Servers: " + ", ".join(server_urls))
    elif spec.get("host"):
        schemes = spec.get("schemes") or ["https"]
        base_path = spec.get("basePath", "")
        lines.append(f"Servers: {schemes[0]}://{spec['host']}{base_path}")

    components = spec.get("components") if isinstance(spec.get("components"), dict) else {}
    sec_schemes = components.get("securitySchemes") or spec.get("securityDefinitions")
    if isinstance(sec_schemes, dict) and sec_schemes:
        scheme_parts: list[str] = []
        for name, scheme in sec_schemes.items():
            resolved = _resolve_ref(spec, scheme)
            if isinstance(resolved, dict):
                stype = resolved.get("type", "unknown")
                detail = resolved.get("scheme") or resolved.get("in") or ""
                extra = resolved.get("name") or ""
                desc = " ".join(part for part in (stype, detail, extra) if part)
                scheme_parts.append(f"{name} ({desc})")
        if scheme_parts:
            lines.append("Security Schemes: " + ", ".join(scheme_parts))

    paths = spec.get("paths")
    if isinstance(paths, dict):
        lines.append("GET Endpoints:")
        for path, path_item in paths.items():
            if not isinstance(path_item, dict):
                continue
            get_op = path_item.get("get")
            if not isinstance(get_op, dict):
                continue

            summary = get_op.get("summary") or get_op.get("description") or ""
            summary = re.sub(r"\s+", " ", str(summary)).strip()

            raw_params = []
            if isinstance(path_item.get("parameters"), list):
                raw_params.extend(path_item["parameters"])
            if isinstance(get_op.get("parameters"), list):
                raw_params.extend(get_op["parameters"])

            params_desc: list[str] = []
            for p in raw_params:
                rp = _resolve_ref(spec, p)
                if isinstance(rp, dict) and rp.get("name"):
                    loc = rp.get("in", "")
                    req = "*" if rp.get("required") else ""
                    params_desc.append(f"{rp['name']}{req}({loc})" if loc else f"{rp['name']}{req}")

            resp_keys = _extract_response_keys(spec, get_op)

            lines.append(f"- GET {path}")
            if summary:
                lines.append(f"  Summary: {summary}")
            if params_desc:
                lines.append(f"  Parameters: {', '.join(params_desc)}")
            if resp_keys:
                lines.append(f"  Response Keys: {', '.join(resp_keys)}")

    result = "\n".join(lines)
    logger.info("Loaded OpenAPI summary (%d characters)", len(result))
    return result


def trim_text(text: str, limit: int | None = None) -> str:
    """Trim documentation text to limit (default LLM_MAX_INPUT_CHARS) keeping keyword-relevant paragraphs."""
    if limit is None:
        raw_limit = os.environ.get("LLM_MAX_INPUT_CHARS", str(DEFAULT_MAX_INPUT_CHARS)).strip()
        try:
            limit = int(raw_limit) if raw_limit else DEFAULT_MAX_INPUT_CHARS
        except ValueError:
            limit = DEFAULT_MAX_INPUT_CHARS

    if len(text) <= limit:
        return text

    paragraphs = re.split(r"\n\s*\n", text)
    if len(paragraphs) == 1:
        paragraphs = text.splitlines()

    kept: list[str] = []
    for para in paragraphs:
        lower_para = para.lower()
        if any(kw in lower_para for kw in TRIM_KEYWORDS):
            kept.append(para)

    if not kept:
        return text[:limit]

    trimmed = "\n\n".join(kept)
    if len(trimmed) > limit:
        trimmed = trimmed[:limit]
    return trimmed
