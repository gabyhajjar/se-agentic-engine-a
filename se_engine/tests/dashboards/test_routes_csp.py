"""CSP contract for the dashboard render responses.

edge-proxy applies its baseline CSP only when the app sends none
(``?Content-Security-Policy`` default in the Caddyfile), so this header is
what browsers actually enforce on /dash pages — it must be complete on its
own, including frame-ancestors.
"""

from __future__ import annotations

from se_engine.dashboards.routes import _csp_headers


def test_vega_csp_is_self_hosted_and_evalless() -> None:
    csp = _csp_headers("vega")["Content-Security-Policy"]
    assert "script-src 'self' 'unsafe-inline'" in csp
    assert "cdn.plot.ly" not in csp
    # no unsafe-eval anywhere: vega must run on the AST interpreter
    assert "unsafe-eval" not in csp
    assert "frame-ancestors 'none'" in csp


def test_plotly_rollback_csp_allows_plotly_cdn_only() -> None:
    csp = _csp_headers("plotly")["Content-Security-Policy"]
    assert "https://cdn.plot.ly" in csp
    assert "unsafe-eval" not in csp
    assert "frame-ancestors 'none'" in csp
