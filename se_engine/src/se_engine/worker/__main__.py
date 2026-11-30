"""``python -m se_engine.worker`` — run the worker app under uvicorn.

Binds the internal ``:8000`` (only ``edge-proxy`` is public). ``uvicorn`` is
imported here, not at package import time, so ``import se_engine.worker`` stays
dependency-light for tests / other importers.
"""

from __future__ import annotations

import os

import uvicorn

from .app import app


def main() -> None:
    uvicorn.run(
        app,
        host=os.getenv("HOST", "0.0.0.0"),  # noqa: S104 — internal network only; edge-proxy is the sole public face
        port=int(os.getenv("PORT", "8000")),
        log_config=None,  # structlog owns logging (configured in the lifespan)
    )


if __name__ == "__main__":
    main()
