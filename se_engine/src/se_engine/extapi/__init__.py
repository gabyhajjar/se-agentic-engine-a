"""``se_engine.extapi`` — the public cross-engine REST API (``/v1``, P8-12).

The third front door over ``se_engine.actions.dispatch()`` (after the bot and
the read-only MCP gateway), and the FULL one: all registered actions plus
governed table read/write through ``secure_query``, behind per-key RBAC that
reuses ``app.roles``/``app.permissions`` verbatim. Runs as the ``api-gateway``
container under the dedicated write-capable ``app_api`` DB role (migration
019); public only via ``edge-proxy`` ``/v1/*``.

See ``architecture-redesign/09-external-api.md`` for the reference.
"""

from .surface import V1_ACTIONS  # noqa: F401

__all__ = ["V1_ACTIONS"]
