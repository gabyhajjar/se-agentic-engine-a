"""``python -m se_engine.mcp`` — parity entrypoint for ``se_engine.mcp.server``.

Compose runs the explicit ``python -m se_engine.mcp.server`` (see
``03-topology-and-compose.md``); this shim lets ``python -m se_engine.mcp`` work
the same way. ``uvicorn`` is imported lazily inside :func:`server.main`.
"""

from __future__ import annotations

from .server import main

if __name__ == "__main__":
    main()
