"""HMAC-signed session cookie for the admin portal.

The portal historically relied on HTTP Basic Auth at the edge. That works
for ops scripts but Chrome's basic-auth credential cache is unreliable on
polled fetch requests (it occasionally drops the cached Authorization
header, gets a 401 + WWW-Authenticate from Caddy, and pops its native
credential dialog). Replacing it with a signed session cookie eliminates
that whole class of UX bugs and gives us a real "sign out" affordance.

Wire format:
    <base64url(payload_json)>.<base64url(hmac_sha256(payload_json))>

Payload is `{actor_email, issued_at, expires_at}` — all UTC unix seconds.
HMAC is computed over the *raw payload bytes*, not the base64. The cookie
is stateless: no database row, no Redis entry. To revoke a session, rotate
ADMIN_SESSION_SECRET (every cookie becomes invalid).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass


class SessionError(Exception):
    """Cookie is missing, malformed, tampered, or expired."""


@dataclass(frozen=True)
class SessionClaims:
    actor_email: str
    issued_at: int
    expires_at: int


def make_cookie(
    *, secret: str, actor_email: str, ttl_seconds: int, now: int | None = None
) -> str:
    """Mint a fresh session cookie value. ``now`` is overridable for tests."""
    if not secret:
        raise SessionError("session secret is empty; refusing to mint cookie")
    if not actor_email:
        raise SessionError("actor_email is required")
    if ttl_seconds <= 0:
        raise SessionError("ttl_seconds must be positive")

    issued = int(time.time()) if now is None else now
    expires = issued + ttl_seconds
    payload = json.dumps(
        {"actor_email": actor_email, "issued_at": issued, "expires_at": expires},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    return f"{_b64(payload)}.{_b64(sig)}"


def verify_cookie(
    *, secret: str, cookie_value: str, now: int | None = None
) -> SessionClaims:
    """Validate a cookie. Raises SessionError on any failure path so
    callers get a single exception type to catch."""
    if not secret:
        raise SessionError("session secret is empty; cannot verify cookie")
    if not cookie_value or "." not in cookie_value:
        raise SessionError("malformed cookie")

    payload_b64, sig_b64 = cookie_value.split(".", 1)
    try:
        payload = _b64d(payload_b64)
        sig = _b64d(sig_b64)
    except Exception as e:
        raise SessionError(f"base64 decode failed: {e}") from e

    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, sig):
        raise SessionError("signature mismatch (tampered or wrong secret)")

    try:
        data = json.loads(payload.decode("utf-8"))
    except Exception as e:
        raise SessionError(f"payload decode failed: {e}") from e

    try:
        actor_email = str(data["actor_email"])
        issued_at = int(data["issued_at"])
        expires_at = int(data["expires_at"])
    except (KeyError, TypeError, ValueError) as e:
        raise SessionError(f"payload missing required field: {e}") from e

    current = int(time.time()) if now is None else now
    if current >= expires_at:
        raise SessionError("session expired")

    return SessionClaims(
        actor_email=actor_email, issued_at=issued_at, expires_at=expires_at
    )


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64d(s: str) -> bytes:
    # base64.urlsafe_b64decode requires padding; pad up to a multiple of 4.
    padded = s + "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(padded)
