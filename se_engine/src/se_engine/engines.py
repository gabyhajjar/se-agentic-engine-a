"""Canonical FY26 H2 portfolio engine (project) tenant slugs — Python side.

The complete typed list has lived only in the SPA
(``services/admin-portal/ui/src/lib/engines.ts`` ``ENGINE_TENANTS``) and the
dictionary pack headers (``dictionary/tables/*.yaml`` ``engine:`` +
``dictionary/dictionary.yaml`` ``owner_engine``). The cross-engine /v1 API keys
carry a per-key ``engine`` tag that must validate against a CLOSED set
server-side, so the ten slugs are mirrored here. Keep the three sources in sync
— the slugs are a data contract (P8-12), not a convenience.

The slug grammar is the registry's engine-tag grammar
(``se_engine.admin.schemas._ENGINE_SLUG_RE``): lowercase, digits, ``_``/``-``,
leading ``<num>-``.
"""

from __future__ import annotations

# slug -> official project name from the FY26 H2 leadership brief.
ENGINE_TENANTS: dict[str, str] = {
    "1-pipeline-activities-be": "Pipeline, Activities & BE Engagement",
    "2-partner-acceleration": "Partner Acceleration Loop",
    "3-cx-tac-governance": "CX Handover & TAC Escalation Governance",
    "4-field-enablement": "Field & Demo Enablement",
    "5-events-experience": "Events & Experience",
    "6-market-insights": "Market Visibility & Insights Hub",
    "7-vertical-knowledge": "Vertical Knowledge & Industry Architecture",
    "8-data-integrations-platform": "Data & Integrations Enablement Platform",
    "9-operational-ai": "Operational AI & Automation",
    "10-ecosystem-communities": "Ecosystem Communities & Channel Development",
}

ENGINE_TENANT_SLUGS: frozenset[str] = frozenset(ENGINE_TENANTS)


def is_engine_slug(value: str) -> bool:
    """True iff ``value`` is one of the ten canonical portfolio tenant slugs."""
    return value in ENGINE_TENANT_SLUGS


__all__ = ["ENGINE_TENANTS", "ENGINE_TENANT_SLUGS", "is_engine_slug"]
