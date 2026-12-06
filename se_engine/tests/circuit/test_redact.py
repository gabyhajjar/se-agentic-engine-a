"""CIRCUIT echoes the appkey in some error bodies; it must never reach logs or audit."""

from __future__ import annotations

from se_engine.circuit.errors import Upstream

# The shape CIRCUIT answered with for an unknown session id (6 Dec 2026), with a fake key.
ECHO = ('{"error":{"message":"list index out of range","param":"invalid_api_error"},'
        '"user":"{\\"appkey\\": \\"fake-appkey-0000\\", \\"session_id\\": \\"s\\"}"}')


def test_the_echoed_key_is_redacted_from_the_error_text() -> None:
    e = Upstream(400, ECHO)
    assert "FAKE" not in str(e) and "FAKE" not in e.body
    assert '\\"appkey\\": \\"[redacted]\\"' in e.body
    assert "list index out of range" in str(e)  # the session-reset check still sees it
