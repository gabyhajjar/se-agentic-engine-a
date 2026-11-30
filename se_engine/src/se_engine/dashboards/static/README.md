# Vendored dashboard bundles

Self-hosted so `/dash/*` pages load zero external scripts (CSP `script-src 'self'`).
Served by the StaticFiles mount at `/dash/static` (see `server.py`); shipped in the
wheel via the `package-data` globs in `se_engine/pyproject.toml`.

| File | Package | Version | Source |
|---|---|---|---|
| `vega.min.js` | vega | 6.2.0 | `cdn.jsdelivr.net/npm/vega@6.2.0/build/vega.min.js` |
| `vega-lite.min.js` | vega-lite | 6.4.3 | `cdn.jsdelivr.net/npm/vega-lite@6.4.3/build/vega-lite.min.js` |
| `vega-embed.min.js` | vega-embed | 7.x | `cdn.jsdelivr.net/npm/vega-embed@7/build/vega-embed.min.js` |
| `vega-interpreter.min.js` | vega-interpreter | 2.2.1 | **built, not downloaded — see below** |
| `ag-grid-community.min.js` | ag-grid-community | 36.0.1 | not in the source: the Dockerfile takes it from npm (locked in `services/admin-portal/ui`) and checks its SHA-256 |
| `ag-grid.min.css` / `ag-theme-quartz.min.css` | ag-grid-community | 36.0.1 | same package, `styles/` (legacy CSS themes — the grid is created with `theme: "legacy"`) |

## vega-interpreter build recipe

The v2 npm package is **ESM-only** (`"type": "module"`, no UMD build) — loading its
`build/vega-interpreter.js` from a classic `<script>` tag throws
`Cannot use import statement outside a module` and silently leaves
`vega.expressionInterpreter` undefined, which makes vega fall back to
`Function`-based expression compilation (blocked under our CSP). So we bundle it
ourselves as an IIFE that merges the export into the `vega` global, matching the
old v1 UMD contract the template relies on:

```bash
npm install vega-interpreter@2.2.1 esbuild
cat > entry.js <<'EOF'
import * as interp from 'vega-interpreter';
const g = typeof window !== 'undefined' ? window : globalThis;
g.vega = Object.assign(g.vega || {}, interp);
EOF
npx esbuild entry.js --bundle --minify --format=iife \
  --banner:js="/* vega-interpreter@2.2.1 ... */" \
  --outfile=vega-interpreter.min.js
```

`tests/dashboards/test_static_assets.py` guards the load contract (no ESM syntax,
interpreter symbol present, all bundles non-empty) and pins each bundle's sha256, so
an accidental change to a vendored file fails CI — refresh those hashes in the test
(`sha256sum se_engine/src/se_engine/dashboards/static/*`) when you deliberately
upgrade a bundle.
