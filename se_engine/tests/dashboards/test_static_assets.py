"""Contract tests for the vendored /dash/static bundles.

These files load from classic ``<script>``/``<link>`` tags in
``dashboard_vega.html`` — an ESM-format bundle would throw
``Cannot use import statement outside a module`` and silently break the
CSP-safe interpreter wiring (exactly the failure the vega-interpreter v2
package shipped us: it is ESM-only and had to be re-bundled as an IIFE —
see ``static/README.md``).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

STATIC = Path(__file__).parents[2] / "src" / "se_engine" / "dashboards" / "static"

SCRIPT_BUNDLES = [
    "vega.min.js",
    "vega-lite.min.js",
    "vega-embed.min.js",
    "vega-interpreter.min.js",
    "ag-grid-community.min.js",
]
CSS_BUNDLES = ["ag-grid.min.css", "ag-theme-quartz.min.css"]

# Pinned checksums of the vendored bundles (versions in static/README.md).
# These files execute with full page privileges on every dashboard — a
# truncated or tampered re-vendor must fail CI, not ship. When intentionally
# bumping a bundle: verify the new file against the upstream release, then
# refresh its hash here (`sha256sum se_engine/src/se_engine/dashboards/static/*`).
BUNDLE_SHA256 = {
    "vega.min.js": "ea6a5936381d06f912466354e2b6a20eb66c4d41f1ca9dff1e0236dfee6ee392",
    "vega-lite.min.js": "35a9821df838825b05a6a73e9414b58747a1b18321583858ed903c66393a5c7e",
    "vega-embed.min.js": "c36254270219eee58fb9b1d954decad954fb07bfc9ab780c5d4401bd445cd50c",
    "vega-interpreter.min.js": "e1024840f9638868be411b4f2d70c4742212c0fdeef82d86e6cad7298d4ceb9e",
    "ag-grid-community.min.js": "55cc7506b4df3ed5784a0e2c3d9681773590917672be5c8906e5bb3879d7942e",
    "ag-grid.min.css": "8b600549266998bbc60d5b2ab9030bca6c29ed4c9a6212216fa97c1da25f21ff",
    "ag-theme-quartz.min.css": "f602c4ef756daeb52a38aa75d6281c15437df17fde4797f36c097989b891cc90",
}

# Not kept in the source: the Dockerfile takes this file from the locked npm
# package and checks the same SHA-256 there (secret scanners flag its
# identifiers). The checks below run on it only when it is present.
PROVIDED_AT_BUILD = {"ag-grid-community.min.js"}


def _present(name: str) -> bool:
    return name not in PROVIDED_AT_BUILD or (STATIC / name).is_file()


_ESM_TOPLEVEL = re.compile(r"^\s*(import[\s{\"']|export[\s{])", re.MULTILINE)


def _body(name: str) -> str:
    text = STATIC.joinpath(name).read_text(encoding="utf-8")
    # ignore any leading /* provenance banner */ before checking syntax
    return re.sub(r"^\s*(/\*.*?\*/\s*)+", "", text, flags=re.DOTALL)


def test_all_bundles_present_and_nonempty() -> None:
    for name in SCRIPT_BUNDLES + CSS_BUNDLES:
        if not _present(name):
            continue
        path = STATIC / name
        assert path.is_file(), f"missing vendored bundle: {name}"
        assert path.stat().st_size > 1000, f"suspiciously small bundle: {name}"


def test_bundle_checksums_are_pinned() -> None:
    assert set(BUNDLE_SHA256) == set(SCRIPT_BUNDLES + CSS_BUNDLES)
    for name, expected in BUNDLE_SHA256.items():
        if not _present(name):
            continue
        digest = hashlib.sha256(STATIC.joinpath(name).read_bytes()).hexdigest()
        assert digest == expected, (
            f"{name} does not match its pinned sha256 — if this is an "
            "intentional version bump, verify the file against the upstream "
            "release and update BUNDLE_SHA256 (+ static/README.md)"
        )


def test_script_bundles_are_classic_script_compatible() -> None:
    for name in SCRIPT_BUNDLES:
        if not _present(name):
            continue
        head = _body(name)[:2000]
        assert not _ESM_TOPLEVEL.search(head), (
            f"{name} looks like an ESM module — it will throw "
            "'Cannot use import statement outside a module' in a classic "
            "<script> tag; vendor the UMD/IIFE build instead"
        )


def test_interpreter_bundle_exports_expression_interpreter() -> None:
    body = _body("vega-interpreter.min.js")
    assert "expressionInterpreter" in body, (
        "vega-interpreter bundle must register vega.expressionInterpreter — "
        "without it vega falls back to Function() compilation, which the "
        "dashboard CSP (no unsafe-eval) blocks"
    )


def test_template_references_only_vendored_assets() -> None:
    template = (
        STATIC.parent / "templates" / "dashboard_vega.html"
    ).read_text(encoding="utf-8")
    for name in SCRIPT_BUNDLES + CSS_BUNDLES:
        assert name in template, f"template no longer loads {name}"
    # every script src must be static_base-relative — no external CDNs
    for src in re.findall(r'<script src="([^"]+)"', template):
        assert src.startswith("{{ static_base }}/"), f"external script: {src}"
