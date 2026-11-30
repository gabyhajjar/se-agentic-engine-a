"""Token logic: dashboard URL signing/verification (single implementation).

P0 moves the dashboard-URL signing helpers here. The OAuth2 token *lifecycles*
fold in during P1 but live in their respective subpackages rather than here,
because the two flows differ (Okta basic-auth client-credentials vs Graph
client-credentials, different Redis keys, different metrics): the CIRCUIT/Okta
token manager is ``se_engine.circuit.tokens`` and the Graph token manager is
``se_engine.sharepoint.tokens``. Keeping them in their callers' subpackages is
the behaviour-preserving P1 move; a later refinement may unify them here.
"""

from se_engine.tokens.dashboard_urls import (
    TOKEN_SALT,
    BadDashboardToken,
    make_dashboard_url,
    make_token,
    verify_token,
)

__all__ = [
    "TOKEN_SALT",
    "BadDashboardToken",
    "make_dashboard_url",
    "make_token",
    "verify_token",
]
