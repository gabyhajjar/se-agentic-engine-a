"""Prompt library viewer + reload trigger.

Reads /srv/prompts (bind-mounted read-only into the container) for the
viewer, and proxies POST /admin/prompts/reload to ai-engine.

When /srv/prompts isn't mounted (or empty), returns a structured 'no
library mounted' response so the SPA can render a helpful empty state.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator

from se_engine.prompt_store import DEFAULT_SYSTEM_PROMPT

from ..downstream import DownstreamError
from ..route_helpers import request_id as get_request_id, write_audit

router = APIRouter(prefix="/api/prompts")

PROMPTS_DIR = Path(os.getenv("PROMPTS_DIR", "/srv/prompts"))
# The single, editable CIRCUIT system prompt. The worker reads the same file
# (shared volume) on reload. Must match Settings.SYSTEM_PROMPT_PATH.
SYSTEM_PROMPT_FILE = PROMPTS_DIR / "system_prompt.txt"
MAX_PROMPT_BYTES = 100_000


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class SystemPromptBody(BaseModel):
    content: str

    @field_validator("content")
    @classmethod
    def _non_empty_and_bounded(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("system prompt must not be empty")
        if len(v.encode("utf-8")) > MAX_PROMPT_BYTES:
            raise ValueError(f"system prompt exceeds {MAX_PROMPT_BYTES} bytes")
        return v


@router.get("/system")
async def get_system_prompt(request: Request) -> JSONResponse:
    """Return the current editable system prompt.

    Reads the file if present; otherwise returns the bundled default so the
    editor is pre-populated with the canonical prompt and a Save creates the file.
    """
    try:
        if SYSTEM_PROMPT_FILE.is_file():
            content = SYSTEM_PROMPT_FILE.read_text(encoding="utf-8")
            source = "file"
        else:
            content = DEFAULT_SYSTEM_PROMPT
            source = "default"
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail={"code": "read_failed", "message": f"could not read prompt: {e}"},
        )
    return JSONResponse({
        "content": content,
        "source": source,
        "path": str(SYSTEM_PROMPT_FILE),
        "size_bytes": len(content.encode("utf-8")),
        "sha256": _sha256(content),
    })


@router.put("/system")
async def put_system_prompt(body: SystemPromptBody, request: Request) -> JSONResponse:
    """Persist an edited system prompt to the shared file.

    This only writes the file — call POST /api/prompts/reload afterwards to swap
    it into the running engine.
    """
    try:
        SYSTEM_PROMPT_FILE.parent.mkdir(parents=True, exist_ok=True)
        SYSTEM_PROMPT_FILE.write_text(body.content, encoding="utf-8")
    except OSError as e:
        await write_audit(
            request, action="edit_system_prompt", result="error",
            resource=f"prompts:{SYSTEM_PROMPT_FILE}", error=str(e),
        )
        raise HTTPException(
            status_code=500,
            detail={"code": "write_failed",
                    "message": f"could not write prompt file: {e}"},
        )
    sha = _sha256(body.content)
    await write_audit(
        request, action="edit_system_prompt", result="ok",
        resource=f"prompts:{SYSTEM_PROMPT_FILE}",
        payload={"size_bytes": len(body.content.encode("utf-8")), "sha256": sha},
    )
    return JSONResponse({
        "ok": True,
        "path": str(SYSTEM_PROMPT_FILE),
        "size_bytes": len(body.content.encode("utf-8")),
        "sha256": sha,
        "note": "Saved. Click 'Reload into engine' to apply it to the live LLM.",
    })


@router.get("")
async def list_prompts(request: Request) -> JSONResponse:
    if not PROMPTS_DIR.exists():
        return JSONResponse({
            "prompts": [],
            "git_sha": None,
            "loaded_at": None,
            "mounted": False,
            "message": f"{PROMPTS_DIR} is not mounted",
        })

    prompts: list[dict[str, Any]] = []
    for path in sorted(PROMPTS_DIR.rglob("*.yaml")) + sorted(PROMPTS_DIR.rglob("*.yml")):
        try:
            text_content = path.read_text(encoding="utf-8")
        except Exception as e:
            prompts.append({
                "id": path.stem,
                "path": str(path.relative_to(PROMPTS_DIR)),
                "error": f"read failed: {e}",
            })
            continue
        prompts.append({
            "id": path.stem,
            "path": str(path.relative_to(PROMPTS_DIR)),
            "size_bytes": len(text_content.encode("utf-8")),
            "yaml": text_content,
        })

    git_sha: str | None = None
    try:
        result = subprocess.run(
            ["git", "-C", str(PROMPTS_DIR), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=2,
        )
        if result.returncode == 0:
            git_sha = result.stdout.strip()
    except Exception:
        pass

    return JSONResponse({
        "prompts": prompts,
        "git_sha": git_sha,
        "mounted": True,
        "count": len(prompts),
    })


@router.post("/reload")
async def reload_prompts(request: Request) -> JSONResponse:
    downstream = request.app.state.downstream
    try:
        result = await downstream.worker_reload_prompts(
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="reload_prompts", result="error", error=str(e),
        )
        raise

    await write_audit(
        request, action="reload_prompts", result="ok",
        payload={"downstream_response": result},
    )
    return JSONResponse(result)
