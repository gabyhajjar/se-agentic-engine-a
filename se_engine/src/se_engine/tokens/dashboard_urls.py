"""Signed URL tokens for dashboard access.

The single canonical implementation (moved from ai_engine/dashboards/tokens.py,
which was byte-identical to the old dashboard_service.tokens copy). Both the
dashboard creator (ai-engine) and the renderer (dashboard-service) import from
here so the token format can no longer fork. The shared invariants:
``TOKEN_SALT = "dashboard"``, payload is a JSON-serializable dict, signature
uses itsdangerous URLSafeTimedSerializer.
"""

from __future__ import annotations

from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

TOKEN_SALT = "dashboard"


class BadDashboardToken(Exception):
    """Raised for missing / tampered / expired tokens. Use this in HTTP handlers."""


def _serializer(secret_key: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret_key=secret_key, salt=TOKEN_SALT)


def make_token(
    secret_key: str,
    *,
    dashboard_id: str,
    owner_user_id: int,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "dashboard_id": dashboard_id,
        "owner_user_id": owner_user_id,
    }
    if extra_claims:
        payload.update(extra_claims)
    return _serializer(secret_key).dumps(payload)


def verify_token(
    secret_key: str,
    token: str,
    *,
    expected_dashboard_id: str,
    max_age_seconds: int,
) -> dict[str, Any]:
    try:
        payload = _serializer(secret_key).loads(token, max_age=max_age_seconds)
    except SignatureExpired as e:
        raise BadDashboardToken(f"token expired: {e}") from e
    except BadSignature as e:
        raise BadDashboardToken(f"token signature invalid: {e}") from e
    if not isinstance(payload, dict):
        raise BadDashboardToken("token payload is not an object")
    if payload.get("dashboard_id") != expected_dashboard_id:
        raise BadDashboardToken("dashboard_id mismatch")
    return payload


def make_dashboard_url(
    settings: Any, *, dashboard_id: str, owner_user_id: int
) -> str | None:
    """The canonical signed dashboard URL: ``{base}/dash/{id}?t={token}``.

    One implementation for every minting site (get_dashboard, create_dashboard,
    daily_brief, the demo seeder) so the URL format can no longer fork. Returns
    None when no signing secret is configured."""
    if not getattr(settings, "DASHBOARD_URL_SECRET", ""):
        return None
    token = make_token(
        settings.DASHBOARD_URL_SECRET,
        dashboard_id=dashboard_id,
        owner_user_id=owner_user_id,
    )
    base = settings.DASHBOARD_BASE_URL.rstrip("/")
    return f"{base}/dash/{dashboard_id}?t={token}"
