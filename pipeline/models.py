"""Pydantic data models for specifications, normalized outputs, and pipeline results."""

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

ENDPOINT_KEYS = ("current_user", "list_users", "list_usage")


class Endpoint(BaseModel):
    """HTTP endpoint definition extracted from API documentation."""

    method: str
    path: str
    query_params: list[str] = Field(default_factory=list)
    response_items_key: str | None = None


class Auth(BaseModel):
    """Authentication configuration for the target API."""

    type: Literal["bearer_token", "api_key_header", "api_key_query", "basic", "oauth2", "api_key"]
    header: str | None = None
    query_param: str | None = None
    token_url: str | None = None
    grant_type: Literal["client_credentials", "refresh_token"] | None = None
    scopes: list[str] = Field(default_factory=list)
    required_credentials: list[str] = Field(default_factory=list)


class Pagination(BaseModel):
    """Pagination strategy and parameter mapping."""

    style: Literal["page_token", "cursor", "offset", "page_number", "link_header", "none"] = "none"
    param_names: dict[str, Any] = Field(default_factory=dict)
    next_token_path: str | None = None
    max_page_size: int | None = None


class RateLimits(BaseModel):
    """Rate limiting details, headers, and client-side throttle settings."""

    description: str | None = None
    retry_header: str | None = None
    requests_per_minute: int | None = None
    limit: int | None = None
    window_seconds: int | None = None


class ErrorCode(BaseModel):
    """HTTP error status code and its documented meaning."""

    status: int
    meaning: str = ""


class FieldMapping(BaseModel):
    """Mapping from source API fields (dot-paths) to normalized schema fields."""

    users: dict[str, str | None] = Field(
        default_factory=lambda: {
            "id": "id",
            "email": "email",
            "name": "name",
            "role": "role",
            "status": "status",
            "created_at": "created_at",
            "last_active_at": "last_active_at",
        }
    )
    usage: dict[str, str | None] = Field(
        default_factory=lambda: {
            "user_id": "user_id",
            "activity_type": "activity_type",
            "timestamp": "timestamp",
        }
    )


class Spec(BaseModel):
    """Structured API integration specification."""

    app_name: str | None = None
    base_url: str | None = None
    auth: Auth | None = None
    endpoints: dict[Literal["current_user", "list_users", "list_usage"], Endpoint | None] = Field(
        default_factory=lambda: {
            "current_user": None,
            "list_users": None,
            "list_usage": None,
        }
    )
    pagination: Pagination | None = None
    rate_limits: RateLimits | None = None
    error_codes: list[ErrorCode] = Field(default_factory=list)
    usage_meaning: str | None = None
    field_mapping: FieldMapping = Field(default_factory=FieldMapping)

    @field_validator("endpoints", mode="after")
    @classmethod
    def _ensure_endpoint_keys(
        cls,
        value: dict[Literal["current_user", "list_users", "list_usage"], Endpoint | None],
    ) -> dict[Literal["current_user", "list_users", "list_usage"], Endpoint | None]:
        """Ensure all expected endpoint keys exist, defaulting missing ones to None."""
        for key in ENDPOINT_KEYS:
            value.setdefault(key, None)
        return value


class User(BaseModel):
    """Normalized user record across any integrated application."""

    id: str | None = None
    email: str | None = None
    name: str | None = None
    role: str | None = None
    status: str | None = None
    created_at: str | None = None
    last_active_at: str | None = None


class UsageRecord(BaseModel):
    """Normalized usage/activity record across any integrated application."""

    user_id: str | None = None
    activity_type: str | None = None
    timestamp: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class GenerationOptions(BaseModel):
    """User-selected components and extra instructions from the Ask step."""

    api_client: bool = True
    auth_setup: bool = True
    users_retrieval: bool = True
    usage_retrieval: bool = True
    error_handling: bool = True
    pagination: bool = True
    logging: bool = True
    extra_instructions: str = ""


class CheckResult(BaseModel):
    """Result of a single validation or static analysis check."""

    check: str
    status: Literal["pass", "fail", "warn"]
    detail: str = ""


class ScenarioResult(BaseModel):
    """Result of running a sandboxed verification scenario."""

    name: str
    passed: bool
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    mock_requests: list[dict[str, str]] = Field(default_factory=list)
    logs: str = ""
    detail: str = ""
    users_preview: list[dict[str, Any]] = Field(default_factory=list)
    usage_preview: list[dict[str, Any]] = Field(default_factory=list)
