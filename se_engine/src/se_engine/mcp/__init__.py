"""``se_engine.mcp`` — the read-only MCP gateway (P5, second front door).

A THIN adapter that exposes the warm Postgres copy as an external Model Context
Protocol surface over the SAME ``se_engine.actions.dispatch()`` the internal agent
uses. Read-only v1 (``list_tables``, ``describe_table``, ``query_table``,
``aggregate``, ``get_dashboard``); mutations are a separate, deferred ``app_rw``
write profile. Auth is R5 static hashed bearer tokens (``app.api_tokens`` →
``webex_email`` → existing ``se_engine.authz`` globs), NOT OAuth 2.1.

See ``architecture-redesign/06-mcp-gateway.md``. Public API is intentionally
small; the process entrypoint is ``python -m se_engine.mcp.server``.
"""

from .auth import ResolvedToken, TokenAuthError, hash_token, resolve_token
from .config import Settings
from .tools import MCP_TOOLS, assert_read_only, build_tool_specs, clamp_arguments

__all__ = [
    "MCP_TOOLS",
    "ResolvedToken",
    "Settings",
    "TokenAuthError",
    "assert_read_only",
    "build_tool_specs",
    "clamp_arguments",
    "hash_token",
    "resolve_token",
]
