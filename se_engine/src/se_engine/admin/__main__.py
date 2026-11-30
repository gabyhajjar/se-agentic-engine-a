"""``python -m se_engine.admin`` — run the admin portal JSON API under uvicorn.

This is the ``admin`` process role from ``architecture-redesign/03-topology-and-compose.md``:
the same ``se_engine`` image, bound to the internal ``:8000`` (only ``edge-proxy``
is public), talking to Postgres as the least-privilege ``app_admin`` role. ``uvicorn``
is imported here (not at package import time) so ``import se_engine.admin`` stays
dependency-light for tests and other importers.
"""

from __future__ import annotations

import os

import uvicorn

from .main import app


def main() -> None:
    uvicorn.run(
        app,
        host=os.getenv("HOST", "0.0.0.0"),  # noqa: S104 — internal network only; edge-proxy is the sole public face
        port=int(os.getenv("PORT", "8000")),
        log_config=None,  # structlog owns logging (configured in the lifespan)
    )


if __name__ == "__main__":
    main()
