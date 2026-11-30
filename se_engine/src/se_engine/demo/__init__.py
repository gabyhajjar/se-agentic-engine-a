"""Daily Brief demo support: dashboard seeding + demo preparation.

See architecture-portfolio docs and pilots/DEMO-BRIEF.md. Everything here is
idempotent and safe to re-run — "prepare for the demo" calls it on every reset.
"""

from .dashboard_seed import build_daily_brief_spec, ensure_daily_brief_dashboard

__all__ = ["build_daily_brief_spec", "ensure_daily_brief_dashboard"]
