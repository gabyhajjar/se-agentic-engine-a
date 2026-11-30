"""SPA serving: hashed assets under /assets/* + catch-all → index.html.

The SPA is built into ``settings.SPA_DIST_DIR`` (default /app/dist) by the
multi-stage Dockerfile. In dev, you can point SPA_DIST_DIR at a local
checkout's `ui/dist` after running `npm run build` inside ui/.

Browser URLs sit under /portal/* (edge-proxy strips /portal/ before
reaching us). Vite is configured with ``base: '/portal/'`` so asset URLs
inside index.html are absolute-with-prefix.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

router = APIRouter()


def _with_base_path(html: str) -> str:
    """Serve the SPA under a URL prefix (``BASE_PATH``, e.g. ``/app/se-engine``).

    The build knows only ``/portal/``; the prefix belongs to the platform route.
    """
    base = os.getenv("BASE_PATH", "")
    if not base:
        return html
    html = html.replace('"/portal/', f'"{base}/portal/')
    return html.replace("<head>", f'<head><meta name="se-base" content="{base}" />', 1)


def mount_spa(app, dist_dir: Path) -> None:
    """Mount /assets/* (long-cached) and a catch-all returning index.html.

    Done from main.py so we have access to the app object directly; the
    catch-all must be the very last route registered.
    """
    if dist_dir.exists() and (dist_dir / "assets").exists():
        app.mount(
            "/assets",
            _CachedStaticFiles(directory=str(dist_dir / "assets")),
            name="assets",
        )

    index_path = dist_dir / "index.html"

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_catch_all(full_path: str, request: Request) -> Response:
        # Anything under /api or /healthz or /metrics should already have
        # matched its specific route. If we got here with those prefixes,
        # it means the route is missing — return 404 instead of the SPA.
        if full_path.startswith(("api/", "healthz", "metrics")):
            return JSONResponse({"code": "not_found", "message": full_path}, status_code=404)

        if not index_path.exists():
            return JSONResponse(
                {
                    "code": "spa_unavailable",
                    "message": (
                        "SPA bundle not present at "
                        f"{index_path}. Build the ui/ directory and rebuild "
                        "the container image."
                    ),
                },
                status_code=503,
            )
        return HTMLResponse(_with_base_path(index_path.read_text(encoding="utf-8")))


class _CachedStaticFiles(StaticFiles):
    """StaticFiles with immutable cache headers for hashed Vite output."""

    async def get_response(self, path: str, scope):  # type: ignore[no-untyped-def]
        response = await super().get_response(path, scope)
        if 200 <= response.status_code < 400:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response
