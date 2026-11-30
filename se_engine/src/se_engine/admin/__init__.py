"""``se_engine.admin`` — the ``admin`` process role (portal JSON API + ``/internal/admin/*``).

Folded in from the standalone ``admin-portal`` service (P2.C1). Runs off the
shared ``se_engine`` image via ``python -m se_engine.admin`` as the least-privilege
``app_admin`` DB role. Talks ONLY to Postgres (``app_admin``), Redis, and other
internal services over the docker network — never MS Graph / CIRCUIT / Webex
(hard-rule 7); the Graph-backed registration surface and prompt/authz ops are
reached via the ``worker``'s ``/internal/*`` endpoints.

Kept import-light on purpose: the ASGI app lives in ``se_engine.admin.main`` and
is imported by ``__main__`` at process start, not here.
"""
