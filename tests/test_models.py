"""Unit tests for pipeline.models."""

import pytest
from pydantic import ValidationError

from pipeline.models import Spec


def test_spec_validates_good_sample() -> None:
    good = {
        "app_name": "Calendly",
        "base_url": "https://api.calendly.com",
        "auth": {"type": "bearer_token", "header": "Authorization"},
        "endpoints": {
            "current_user": {"method": "GET", "path": "/users/me"},
            "list_users": {"method": "GET", "path": "/organization_memberships"},
            "list_usage": None,
        },
        "pagination": {"style": "page_token", "param_names": {"token": "page_token"}},
        "rate_limits": {"description": "100 req/min", "retry_header": "Retry-After"},
        "error_codes": [{"status": 429, "meaning": "Too Many Requests"}],
    }
    spec = Spec.model_validate(good)
    assert spec.app_name == "Calendly"
    assert spec.endpoints["current_user"] is not None
    assert spec.endpoints["list_usage"] is None


def test_spec_rejects_bad_sample() -> None:
    bad = {
        "app_name": "BadApp",
        "auth": {"type": "invalid_auth_type"},
    }
    with pytest.raises(ValidationError):
        Spec.model_validate(bad)
