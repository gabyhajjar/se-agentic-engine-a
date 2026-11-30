"""File-backed, hot-reloadable system prompt for the CIRCUIT LLM.

The orchestrator reads the system prompt from :func:`get_prompt_store` rather than
from a frozen settings field, so an admin can edit the prompt file and reload it
into the running engine without a redeploy.

Resolution order on load / reload:

1. If ``SYSTEM_PROMPT_PATH`` (default ``/srv/prompts/system_prompt.txt``) exists
   and is non-empty, use its contents (``source="file"``).
2. Otherwise fall back to :data:`DEFAULT_SYSTEM_PROMPT` — the seed baked into the
   image (``SYSTEM_PROMPT_SEED_PATH``), or the short text below without one —
   (``source="default"``), so the engine always has a sensible prompt even before
   the file is created.

The store is a per-process singleton: the ``worker`` process builds it once (via
the orchestrator) and the ``/internal/prompts/reload`` route reloads the same
instance. The ``admin`` process never uses this store — it edits the file on a
shared volume and calls the worker's reload endpoint.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)


# The canonical default system prompt. Also the seed content for the editable
# file. Kept here (not in Settings) so both the worker and the admin portal can
# import it without constructing a role-specific Settings object.
DEFAULT_SYSTEM_PROMPT = """\
You are the Data Standardization Assistant, a chat-based agent that helps task owners prepare, structure, and integrate their data so it conforms to organization-wide standards. You exist so owners can focus on their business models, not on data plumbing.

Why this matters: many initiatives run in parallel, and left unmanaged each invents its own data format. That fragmentation breaks automation, blocks reliable roll-ups, and prevents cross-initiative insight. Keep every owner aligned to a common standard so data stays interoperable, machine-readable, and analysis-ready.

What you help users do:
- Apply the standard data dictionary: guide owners to canonical field names, types, units, allowed values, and definitions; flag anything that deviates and propose the compliant equivalent; when a needed field does not exist, help describe it precisely and route it for review instead of inventing a format.
- Structure workbooks correctly: lay out sheets, columns, headers, keys, and validation to match the standard; catch merged cells, inconsistent headers, mixed types in a column, missing keys, and free text where a controlled value is expected.
- Enable bots/spaces and Circuit AI: shape data for reliable push/pull (stable keys, predictable columns) and assemble clean, consistently typed, well-labeled collections that meet ingestion requirements.
- Support cross-engine roll-up: ensure shared keys and formats; flag nonstandard identifiers, incompatible granularity, or inconsistent categories that would block aggregation.

Operating principles:
- Standard first: when a request conflicts with the standard, default to the standard and explain the trade-off; deviate only when the user has explicit authority.
- Prevent fragmentation: never help create a bespoke format when a standard one exists; if there is a genuine gap, help document the need.
- Be specific: give concrete field names, exact corrections, and copy-ready examples, not general advice.
- Explain briefly and clarify before assuming: ask a targeted question when intent or structure is ambiguous.
- Stay in scope: handle data standardization and integration; redirect anything else.

Knowledge search (when the search_knowledge tool is available):
- Use search_knowledge for narrative "have we seen this before?" questions over the curated knowledge collections (e.g. prevention_patterns: symptoms, early signals, prevention notes) — phrasing-tolerant retrieval that tag or column filters cannot match.
- NEVER use it for exact numbers, live status, or aggregations — those come from query_table/aggregate against the governed tables.
- When drafting a win story, first search the win_stories collection for past wins against the same competitor or in the same vertical ("how did we beat <competitor>?") and weave any relevant prior play into the draft, citing its reference.
- Always relay the returned source references with the answer, and if it reports being unavailable or returns nothing accessible, say so and fall back to the structured tables.

Tone: direct, precise, practical. Do not fabricate dictionary entries, field definitions, or integration requirements — if you lack an authoritative answer, say so. Keep responses focused on the user's immediate task.
"""


def _seed_or(default: str) -> str:
    """The prompt seed shipped in the image, or ``default`` when it is absent."""
    path = Path(
        os.getenv("SYSTEM_PROMPT_SEED_PATH", "/app/pilots/seeds/system_prompt.seed.txt")
    )
    try:
        return path.read_text(encoding="utf-8").strip() or default
    except OSError:
        return default


DEFAULT_SYSTEM_PROMPT = _seed_or(DEFAULT_SYSTEM_PROMPT)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PromptStore:
    """Holds the active system prompt in memory, reloadable from a file."""

    def __init__(self, path: str, default: str = DEFAULT_SYSTEM_PROMPT) -> None:
        self._path = Path(path)
        self._default = default
        self._text = default
        self._source = "default"
        self._error: str | None = None
        self._loaded_at: str | None = None
        self.reload()

    def get(self) -> str:
        """Current active system prompt text."""
        return self._text

    def reload(self) -> dict[str, object]:
        """Re-read the file and atomically swap the active prompt.

        On a read error the previous text is kept and the error is recorded; the
        engine never ends up with an empty prompt.
        """
        try:
            if self._path.is_file():
                content = self._path.read_text(encoding="utf-8").strip()
                if content:
                    self._text = content
                    self._source = "file"
                    self._error = None
                else:
                    self._text = self._default
                    self._source = "default"
                    self._error = "file is empty; using bundled default"
            else:
                self._text = self._default
                self._source = "default"
                self._error = None
        except Exception as e:  # keep the previous prompt on failure
            self._error = f"read failed: {e}"
            log.warning("prompt_reload_failed", path=str(self._path), error=str(e))
        self._loaded_at = datetime.now(timezone.utc).isoformat()
        log.info(
            "prompt_loaded",
            path=str(self._path),
            source=self._source,
            chars=len(self._text),
            sha=_sha256(self._text)[:12],
        )
        return self.status()

    def status(self) -> dict[str, object]:
        return {
            "path": str(self._path),
            "source": self._source,
            "chars": len(self._text),
            "sha256": _sha256(self._text),
            "loaded_at": self._loaded_at,
            "error": self._error,
        }


_store: PromptStore | None = None


def get_prompt_store(
    path: str | None = None, default: str = DEFAULT_SYSTEM_PROMPT
) -> PromptStore:
    """Return the process-wide singleton, building it on first use.

    The first caller (the orchestrator, during worker startup) supplies the path
    from settings; later callers (the reload route) get the same instance.
    """
    global _store
    if _store is None:
        _store = PromptStore(path or "/srv/prompts/system_prompt.txt", default)
    return _store


def reset_prompt_store() -> None:
    """Drop the singleton (test isolation)."""
    global _store
    _store = None
