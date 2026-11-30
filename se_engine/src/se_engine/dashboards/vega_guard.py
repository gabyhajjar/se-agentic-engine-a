"""Validation for LLM-authored Vega-Lite fragments (VegaChartSpec.vega_lite).

The hard line: the LLM owns the VIEW, never the DATA. A vega_lite fragment may
use the full grammar (marks, encodings, layers, facets, transforms, params) but
must reference no data of its own — the server injects the block's secure_query
result as the sole data source at render time. Anything that could reach
outside that contract (`data`, `datasets`, `url`, expression escapes to
external loaders) is rejected here, at CREATE and again at RENDER.

Vega expressions inside transforms/params are evaluated client-side by
vega-interpreter (AST walker, CSP-safe, no eval and no DOM access), so they are
display-sandboxed by construction; this guard only has to close the data path.
"""

from __future__ import annotations

import json
from typing import Any

MAX_SPEC_BYTES = 30_000
MAX_DEPTH = 12

# Keys the LLM may use at the TOP LEVEL of the fragment. `data`, `datasets`,
# and `config` are deliberately absent: data is injected by the server and the
# theme config is owned by the platform.
ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "$schema", "description", "title",
        "mark", "encoding", "transform", "params",
        "layer", "hconcat", "vconcat", "concat", "facet", "repeat", "spec",
        "columns", "resolve", "projection",
        "width", "height", "autosize", "view", "background", "padding",
    }
)

# Keys that are forbidden ANYWHERE in the fragment (any nesting level).
FORBIDDEN_KEYS_ANYWHERE = frozenset({"url", "data", "datasets", "loader", "usermeta"})


class VegaSpecError(ValueError):
    """Raised when an LLM-authored vega_lite fragment violates the contract."""


def validate_vega_lite(fragment: Any) -> None:
    """Raise VegaSpecError unless `fragment` is a safe view-only spec."""
    if not isinstance(fragment, dict) or not fragment:
        raise VegaSpecError("vega_lite must be a non-empty JSON object")

    try:
        size = len(json.dumps(fragment))
    except (TypeError, ValueError) as e:
        raise VegaSpecError(f"vega_lite is not pure JSON: {e}") from e
    if size > MAX_SPEC_BYTES:
        raise VegaSpecError(
            f"vega_lite too large ({size} bytes > {MAX_SPEC_BYTES}); simplify the spec"
        )

    unknown = set(fragment.keys()) - ALLOWED_TOP_LEVEL_KEYS
    if unknown:
        raise VegaSpecError(
            f"vega_lite top-level keys not allowed: {sorted(unknown)} "
            f"(data is injected by the platform; config/theme is platform-owned)"
        )

    _walk(fragment, depth=0)

    if not _has_view_intent(fragment):
        raise VegaSpecError(
            "vega_lite must declare a view: one of mark, layer, facet, "
            "hconcat, vconcat, concat, repeat or spec"
        )


def _walk(node: Any, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise VegaSpecError(f"vega_lite nesting deeper than {MAX_DEPTH} levels")
    if isinstance(node, dict):
        for k, v in node.items():
            if not isinstance(k, str):
                raise VegaSpecError("vega_lite object keys must be strings")
            # `data` is allowed only as the exact sub-view reference
            # {"data": {"name": ...}} — but since the server injects data at
            # the top level and vega-lite inherits it downward, there is no
            # legitimate use in an authored fragment. Reject everywhere.
            if k in FORBIDDEN_KEYS_ANYWHERE:
                raise VegaSpecError(
                    f"vega_lite key {k!r} is not allowed anywhere in the fragment"
                )
            _walk(v, depth + 1)
    elif isinstance(node, list):
        for item in node:
            _walk(item, depth + 1)
    elif node is not None and not isinstance(node, (str, int, float, bool)):
        raise VegaSpecError(f"vega_lite contains a non-JSON value: {type(node).__name__}")


def _has_view_intent(fragment: dict[str, Any]) -> bool:
    return any(
        k in fragment
        for k in ("mark", "layer", "facet", "hconcat", "vconcat", "concat", "repeat", "spec")
    )
