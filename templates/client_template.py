"""Base template for generated API client integrations."""

import base64
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import requests

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(module)s - %(message)s",
)
logger = logging.getLogger(__name__)

SPEC_CONFIG: dict[str, Any] = {
    "app_name": "ReferenceApp",
    "base_url": "",
    "auth": {"type": "bearer_token", "header": "Authorization"},
    "endpoints": {
        "current_user": {"method": "GET", "path": "/users/me", "response_items_key": None},
        "list_users": {"method": "GET", "path": "/organization_memberships", "response_items_key": "collection"},
        "list_usage": {"method": "GET", "path": "/scheduled_events", "response_items_key": "collection"},
    },
    "pagination": {
        "style": "page_token",
        "param_names": {"token": "page_token", "limit": "count"},
        "next_token_path": "pagination.next_page_token",
        "max_page_size": 100,
    },
    "rate_limits": {"description": None, "retry_header": "Retry-After", "requests_per_minute": None},
    "field_mapping": {
        "users": {
            "id": "id",
            "email": "email",
            "name": "name",
            "role": "role",
            "status": "status",
            "created_at": "created_at",
            "last_active_at": "last_active_at",
        },
        "usage": {
            "user_id": "user_id",
            "activity_type": "activity_type",
            "timestamp": "timestamp",
        },
    },
}

GENERATION_OPTIONS: dict[str, Any] = {
    "api_client": True,
    "auth_setup": True,
    "users_retrieval": True,
    "usage_retrieval": True,
    "error_handling": True,
    "pagination": True,
    "logging": True,
}


class AuthError(Exception):
    """Raised on HTTP 401 Unauthorized responses."""


class PermissionError_(Exception):
    """Raised on HTTP 403 Forbidden responses."""


class NotFoundError(Exception):
    """Raised on HTTP 404 Not Found responses."""


def _get_by_path(data: Any, dot_path: str | None) -> Any:
    """Safely traverse a dot-separated path in a nested dictionary."""
    if not dot_path or not isinstance(data, dict):
        return None
    curr: Any = data
    for part in dot_path.split("."):
        if isinstance(curr, dict) and part in curr:
            curr = curr[part]
        else:
            return None
    return curr


def normalize_user(raw: dict[str, Any], mapping: dict[str, str | None]) -> dict[str, Any]:
    """Normalize a raw API user object into the common User schema."""
    fields = ("id", "email", "name", "role", "status", "created_at", "last_active_at")
    normalized: dict[str, Any] = {}
    for field in fields:
        val = _get_by_path(raw, mapping.get(field))
        normalized[field] = str(val) if val is not None else None
    return normalized


def normalize_usage(raw: dict[str, Any], mapping: dict[str, str | None]) -> dict[str, Any]:
    """Normalize a raw API usage record into the common UsageRecord schema."""
    mapped_paths = {p for p in mapping.values() if p}
    user_id = _get_by_path(raw, mapping.get("user_id"))
    activity_type = _get_by_path(raw, mapping.get("activity_type"))
    timestamp = _get_by_path(raw, mapping.get("timestamp"))
    metadata = {
        k: v for k, v in raw.items()
        if k not in {p.split(".")[0] for p in mapped_paths}
    }
    return {
        "user_id": str(user_id) if user_id is not None else None,
        "activity_type": str(activity_type) if activity_type is not None else None,
        "timestamp": str(timestamp) if timestamp is not None else None,
        "metadata": metadata,
    }


class ApiClient:
    """HTTP GET client supporting multiple auth, pagination, and rate-limit strategies."""

    MAX_ATTEMPTS = 5
    DEFAULT_TIMEOUT = 15

    def __init__(
        self,
        base_url: str,
        token: str = "",
        timeout: int = DEFAULT_TIMEOUT,
        spec: dict[str, Any] | None = None,
        max_requests: int = 200,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout
        self.spec = spec or SPEC_CONFIG
        self.max_requests = max_requests
        self._request_count = 0
        self._last_request_ts = 0.0
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})

        mock_mode = os.environ.get("MOCK_MODE")
        if mock_mode:
            self.session.headers["X-Mock-Mode"] = mock_mode

        self._oauth_access_token: str | None = None
        self._oauth_expires_at: float = 0.0
        if GENERATION_OPTIONS.get("auth_setup", True):
            self._apply_auth()

    def _throttle(self) -> None:
        """Apply client-side throttling based on spec.rate_limits."""
        rl = self.spec.get("rate_limits") or {}
        rpm = rl.get("requests_per_minute")
        if not rpm and rl.get("limit") and rl.get("window_seconds"):
            rpm = (rl["limit"] / max(rl["window_seconds"], 1)) * 60.0
        if rpm and rpm > 0:
            min_interval = 60.0 / float(rpm)
            elapsed = time.monotonic() - self._last_request_ts
            if elapsed < min_interval:
                time.sleep(min_interval - elapsed)

    def _fetch_oauth_token(self, force_refresh: bool = False) -> str:
        """Fetch or refresh an OAuth2 access token using client_credentials or refresh_token."""
        if not force_refresh and self._oauth_access_token and time.time() < self._oauth_expires_at - 30:
            return self._oauth_access_token

        auth_cfg = self.spec.get("auth") or {}
        token_url = os.environ.get("TOKEN_URL") or auth_cfg.get("token_url") or f"{self.base_url}/oauth/token"
        if token_url.startswith("/"):
            token_url = f"{self.base_url}{token_url}"

        grant_type = auth_cfg.get("grant_type") or ("refresh_token" if os.environ.get("REFRESH_TOKEN") else "client_credentials")
        payload: dict[str, str] = {"grant_type": grant_type}
        if grant_type == "refresh_token":
            payload["refresh_token"] = os.environ.get("REFRESH_TOKEN", self._token)
        if os.environ.get("CLIENT_ID"):
            payload["client_id"] = os.environ["CLIENT_ID"]
        if os.environ.get("CLIENT_SECRET"):
            payload["client_secret"] = os.environ["CLIENT_SECRET"]

        resp = self.session.post(token_url, data=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        self._oauth_access_token = data["access_token"]
        self._oauth_expires_at = time.time() + float(data.get("expires_in", 3600))
        return self._oauth_access_token

    def _apply_auth(self, force_refresh: bool = False) -> None:
        """Configure session headers according to spec.auth.type."""
        auth_cfg = self.spec.get("auth") or {}
        auth_type = (auth_cfg.get("type") or "bearer_token").lower()

        if auth_type == "bearer_token":
            header = auth_cfg.get("header") or "Authorization"
            self.session.headers[header] = f"Bearer {self._token}"
        elif auth_type in ("api_key_header", "api_key"):
            header = auth_cfg.get("header") or "X-API-Key"
            key = os.environ.get("API_KEY") or self._token
            self.session.headers[header] = key
        elif auth_type == "basic":
            user = os.environ.get("BASIC_USERNAME", "user")
            pw = os.environ.get("BASIC_PASSWORD") or self._token
            encoded = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
            self.session.headers["Authorization"] = f"Basic {encoded}"
        elif auth_type == "oauth2":
            token = self._fetch_oauth_token(force_refresh=force_refresh)
            header = auth_cfg.get("header") or "Authorization"
            self.session.headers[header] = f"Bearer {token}"

    def _request(self, path: str, params: dict[str, Any] | None = None) -> tuple[Any, dict[str, str]]:
        """Execute a GET request with throttling, retry/backoff, and error handling."""
        if self._request_count >= self.max_requests:
            raise RuntimeError(f"Reached max_requests cap ({self.max_requests})")

        url = path if path.startswith(("http://", "https://")) else f"{self.base_url}/{path.lstrip('/')}"
        query = dict(params or {})
        auth_cfg = self.spec.get("auth") or {}
        auth_type = (auth_cfg.get("type") or "bearer_token").lower()
        if auth_type == "api_key_query" and GENERATION_OPTIONS.get("auth_setup", True):
            q_param = auth_cfg.get("query_param") or "api_key"
            query[q_param] = os.environ.get("API_KEY") or self._token

        backoff = 1.0
        max_tries = self.MAX_ATTEMPTS if GENERATION_OPTIONS.get("error_handling", True) else 1
        refreshed_oauth = False

        for attempt in range(1, max_tries + 1):
            self._throttle()
            self._request_count += 1
            start_time = time.perf_counter()
            response = self.session.get(url, params=query or None, timeout=self.timeout)
            self._last_request_ts = time.monotonic()
            duration_ms = (time.perf_counter() - start_time) * 1000

            if GENERATION_OPTIONS.get("logging", True):
                logger.info("GET %s status=%d duration=%.1fms", path, response.status_code, duration_ms)

            if response.status_code == 401:
                if auth_type == "oauth2" and not refreshed_oauth:
                    refreshed_oauth = True
                    self._apply_auth(force_refresh=True)
                    continue
                raise AuthError(f"Unauthorized (401) for GET {path}")
            if response.status_code == 403:
                raise PermissionError_(f"Forbidden (403) for GET {path}")
            if response.status_code == 404:
                raise NotFoundError(f"Not found (404) for GET {path}")

            if response.status_code == 429 or response.status_code >= 500:
                if attempt == max_tries:
                    response.raise_for_status()
                rl_cfg = self.spec.get("rate_limits") or {}
                retry_hdr = rl_cfg.get("retry_header") or "Retry-After"
                retry_after = response.headers.get(retry_hdr) or response.headers.get("Retry-After")
                wait_seconds = backoff
                if retry_after is not None:
                    try:
                        wait_seconds = max(float(retry_after), 0.0)
                    except ValueError:
                        wait_seconds = backoff
                if GENERATION_OPTIONS.get("logging", True):
                    logger.warning(
                        "Retryable status %d on GET %s (attempt %d/%d); sleeping %.2fs",
                        response.status_code,
                        path,
                        attempt,
                        max_tries,
                        wait_seconds,
                    )
                time.sleep(wait_seconds)
                backoff *= 2
                continue

            if response.headers.get("X-RateLimit-Remaining") == "0":
                reset_val = response.headers.get("X-RateLimit-Reset")
                if reset_val:
                    try:
                        time.sleep(min(max(float(reset_val), 0.0), 5.0))
                    except ValueError:
                        pass

            response.raise_for_status()
            return response.json(), dict(response.headers)

        raise RuntimeError(f"Exhausted {max_tries} attempts for GET {path}")

    def paginate(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        items_key: str | None = "collection",
    ) -> Iterator[dict[str, Any]]:
        """Yield items across all pages following spec.pagination.style."""
        pag = self.spec.get("pagination") or {}
        style = (pag.get("style") or "none").lower()
        pnames = pag.get("param_names") or {}
        query = dict(params or {})

        if not GENERATION_OPTIONS.get("pagination", True):
            style = "none"

        limit_param = pnames.get("limit") or pnames.get("per_page") or pnames.get("count")
        page_size = int(query.get(limit_param, 10)) if limit_param else 10
        offset = 0
        page_num = 1
        next_url: str | None = None

        while True:
            if style == "offset":
                off_param = pnames.get("offset") or "offset"
                query[off_param] = offset
                if limit_param:
                    query[limit_param] = page_size
            elif style == "page_number":
                page_param = pnames.get("page") or "page"
                query[page_param] = page_num
                if limit_param:
                    query[limit_param] = page_size

            target = next_url if (style == "link_header" and next_url) else path
            req_params = None if (style == "link_header" and next_url) else query
            data, headers = self._request(target, params=req_params)

            if isinstance(data, list):
                items = data
            elif isinstance(data, dict) and items_key:
                items = data.get(items_key, [])
            else:
                items = []

            if isinstance(items, list):
                for item in items:
                    yield item

            if style == "none" or not items:
                break

            if style in ("page_token", "cursor"):
                next_path = pag.get("next_token_path")
                next_tok = _get_by_path(data, next_path) if next_path else None
                if not next_tok and isinstance(data, dict):
                    pag_obj = data.get("pagination") or {}
                    if isinstance(pag_obj, dict):
                        next_tok = pag_obj.get("next_page_token") or pag_obj.get("next_cursor")
                    next_tok = next_tok or data.get("next_cursor") or data.get("next_page_token")
                if not next_tok:
                    break
                tok_param = pnames.get("token") or pnames.get("cursor") or ("cursor" if style == "cursor" else "page_token")
                query[tok_param] = next_tok
            elif style == "offset":
                if len(items) < page_size:
                    break
                offset += len(items)
            elif style == "page_number":
                if len(items) < page_size:
                    break
                page_num += 1
            elif style == "link_header":
                link_hdr = headers.get("Link") or headers.get("link") or ""
                next_url = None
                for part in link_hdr.split(","):
                    if 'rel="next"' in part or "rel='next'" in part:
                        start_idx = part.find("<")
                        end_idx = part.find(">")
                        if start_idx != -1 and end_idx != -1:
                            next_url = part[start_idx + 1 : end_idx]
                            break
                if not next_url:
                    break
            else:
                break

    def get_users(self) -> list[dict[str, Any]]:
        """Fetch and normalize all users using spec.endpoints.list_users."""
        ep = (self.spec.get("endpoints") or {}).get("list_users")
        if not ep:
            return []
        mapping = (self.spec.get("field_mapping") or {}).get("users") or {}
        raw_items = list(self.paginate(ep["path"], items_key=ep.get("response_items_key")))
        return [normalize_user(item, mapping) for item in raw_items]

    def get_usage(self, start: datetime | None = None, end: datetime | None = None) -> list[dict[str, Any]]:
        """Fetch and normalize usage records using spec.endpoints.list_usage."""
        ep = (self.spec.get("endpoints") or {}).get("list_usage")
        if not ep:
            return []
        mapping = (self.spec.get("field_mapping") or {}).get("usage") or {}
        params: dict[str, Any] = {}
        qparams = ep.get("query_params") or []
        if start and "min_start_time" in qparams:
            params["min_start_time"] = start.astimezone(timezone.utc).isoformat()
        if end and "max_start_time" in qparams:
            params["max_start_time"] = end.astimezone(timezone.utc).isoformat()
        if start and "min_occurred_at" in qparams:
            params["min_occurred_at"] = start.astimezone(timezone.utc).isoformat()
        if end and "max_occurred_at" in qparams:
            params["max_occurred_at"] = end.astimezone(timezone.utc).isoformat()
        raw_items = list(self.paginate(ep["path"], params=params, items_key=ep.get("response_items_key")))
        return [normalize_usage(item, mapping) for item in raw_items]


def main() -> None:
    """Entry point reading BASE_URL, API_TOKEN, and MAX_REQUESTS from env."""
    base_url = os.environ.get("BASE_URL") or SPEC_CONFIG.get("base_url") or ""
    token = os.environ.get("API_TOKEN") or os.environ.get("API_KEY") or ""
    max_requests = int(os.environ.get("MAX_REQUESTS", "200"))
    client = ApiClient(base_url=base_url, token=token, max_requests=max_requests)

    users = client.get_users() if GENERATION_OPTIONS.get("users_retrieval", True) else []
    end = datetime.now(timezone.utc)
    extra_text = str(GENERATION_OPTIONS.get("extra_instructions") or "")
    days_match = re.search(r"last\s+(\d+)\s+days?", extra_text, flags=re.IGNORECASE)
    if days_match:
        start = end - timedelta(days=int(days_match.group(1)))
    else:
        start = end.replace(hour=0, minute=0, second=0, microsecond=0)
    events = client.get_usage(start=start, end=end) if GENERATION_OPTIONS.get("usage_retrieval", True) else []

    print(
        json.dumps(
            {
                "users_count": len(users),
                "events_count": len(events),
                "users_preview": users[:5],
                "usage_preview": events[:5],
            }
        )
    )


if __name__ == "__main__":
    main()
