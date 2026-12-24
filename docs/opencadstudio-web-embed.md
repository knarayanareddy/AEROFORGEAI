# Embedding the real OpenCADStudio web build

**Status date:** 2026-12-24
**Upstream:** https://github.com/HakanSeven12/OpenCADStudio
**Pinned release:** `v2026.52` (release commit `a9f1cba740f1cf0665d356f4d4ab710a8258600b`)
**Asset:** https://github.com/HakanSeven12/OpenCADStudio/releases/download/v2026.52/OpenCADStudio-v2026.52-web.zip
**License:** GPL-3.0-or-later (explicit notice in `THIRD-PARTY-NOTICES.md` and the workspace UI)

AeroForge can embed the actual OpenCADStudio web build as a separate same-origin
workspace. This gives the web build's CAD feature set (DWG/DXF, 3D solids,
STEP, hatches, blocks and xrefs, layouts and plotting, command line and
automation) without rebuilding those features in TypeScript. It is a separate
program inside an iframe, not a merge of OpenCADStudio code into the AeroForge
single-file bundle. No legal review was performed; the AeroForge owner states
that a licence agreement with the CADAM and OpenCADStudio maintainers is in
place (reaffirmed 2026-12-24) and that the OpenCADStudio license situation is
handled.

## Fetch and verify

The web build is large and is **not committed**. `vendor/opencadstudio-web/` and
`vendor/opencadstudio-web-cache/` are gitignored. Install it with:

```bash
npm run fetch:opencadstudio-web
```

`scripts/fetch-opencadstudio-web.mjs` downloads the pinned zip, verifies its
size and SHA-256 before extraction, checks the archive for path traversal and
symlinks, verifies the archive's `release.json` identity, extracts it to
`vendor/opencadstudio-web/`, and writes the provenance files. Verified values
(last fetch 2026-12-24):

- Zip size: **109,257,693 bytes**
- Zip SHA-256: `4b3b8a747e2970527df5ad51bea52fed85b5c7d8d705d5e665d6aa0b2b8797e4`
- Release identity: `release.json` says version `2026.52`, commit
  `a9f1cba740f1cf0665d356f4d4ab710a8258600b`.
- Extracted: about **304 MB**, with
  `OpenCADStudio-9cdebe0cd833f9b0_bg.wasm` (233,582,735 bytes),
  `OpenCADStudio-f763b3077cd7131a.js` (195,530 bytes), and the upstream `LICENSE`.
- Generated/copied provenance beside the upstream files: `VERSION.json`
  (tag, asset URL, bytes, SHA-256, license, source URL, source commit, fetch
  time), `SOURCE-OFFER.txt` (upstream source and release links, commit, license,
  notice location), and `THIRD-PARTY-NOTICES.md` (copy of the root notice).
  These additions do not modify any upstream file.

If the upstream asset, size, SHA-256, or release identity changes, the script
refuses the download instead of accepting an unverified archive.

Run `npm run verify:production-assets` after fetching. It checks the CADAM
runtime, Solidcraft catalog, OpenCADStudio web build (`VERSION.json`,
`release.json`, `LICENSE`, `SOURCE-OFFER.txt`, `THIRD-PARTY-NOTICES.md`, main JS
and WASM hashes), and the root notices. It exits non-zero with a clear message
when an asset is missing or does not match.

## Serving and routing

Upstream's `index.html` loads absolute `/app/...` paths (JS, WASM, modulepreload,
favicons), so the workspace is served at `/app/` (canonical). The same files are
also an alias at `/opencadstudio/`.

- **Dev/preview:** a Vite plugin in `vite.config.ts` serves `/app/*` and
  `/opencadstudio/*` from `vendor/opencadstudio-web/` using
  `scripts/ocstudio-web.mjs`. A missing build returns 404 with the install hint.
- **Production static preview:** `scripts/serve-static.mjs` serves app files with
  the generated `_headers`. Paths under `/app/` and `/opencadstudio/` are served
  from `vendor/opencadstudio-web/` (override with `--ocs-dir <dir>` or
  `AEROFORGE_OCS_WEB_DIR=<dir>`) with their own headers and no AeroForge CSP or
  `X-Frame-Options`, because the upstream page carries its own CSP meta tag.
- **App CSP:** `scripts/generate-static-headers.mjs` adds `frame-src 'self'` so
  the app can embed `/app/`. The app keeps `frame-ancestors 'none'` and
  `X-Frame-Options: DENY` for itself.
- **Release packaging:** `npm run build:production` and `npm run release:stage`
  still produce the small single-file AeroForge release without OpenCADStudio.
  A deployment that wants the embedded workspace must fetch it and serve it
  separately; this keeps the static release small and does not mix the GPL
  program into the single-file bundle.

## Production release and web-image layout

A production web image or static host must use this layout:

| URL | Source | Notes |
| --- | --- | --- |
| `/`, `/index.html`, `/vendor/cadam/*` | `dist-production/` or `release/cad-studio-v2/` | AeroForge app with generated CSP and security headers from `_headers` |
| `/app/*` | `vendor/opencadstudio-web/` | Canonical OpenCADStudio path; upstream uses absolute `/app/...` URLs. Do not apply AeroForge's CSP, `X-Frame-Options`, or frame-ancestors header to these files; upstream `index.html` carries its own CSP meta tag. |
| `/opencadstudio/*` | `vendor/opencadstudio-web/` | Alias of `/app/` |
| `/app/LICENSE`, `/app/SOURCE-OFFER.txt`, `/app/THIRD-PARTY-NOTICES.md` | `vendor/opencadstudio-web/` | Required GPL-3.0 license, source offer, and notices for the fetched build |
| `/v1/*` | Production API | Same-origin through the reverse proxy; see `docs/same-origin-job-service.md` |

The web image must be built from a checkout that has fetched the assets, or its
Docker build can run `npm run fetch:opencadstudio-web` before copying
`vendor/opencadstudio-web/` and `dist-production/` into the final stage. The
fetch needs network access to the pinned GitHub release and `unzip`; do not
commit the fetched files. Verify inside the image or build stage with:

```sh
npm run fetch:opencadstudio-web
npm run verify:production-assets
npm run build:production
```

Keep `THIRD-PARTY-NOTICES.md` available at the site root as well as inside
`/app/`. The web build is served unchanged. If a host cannot fetch the release
at build time, load the verified `vendor/opencadstudio-web/` directory from a
controlled build context and still run `verify:production-assets` before
publishing.

## UI, handoff, and license notice

`src/components/cad/OpenCADStudioWorkspace.tsx` is mounted in the CAD Studio
section of the production and demo views. It probes only `/app/VERSION.json`
first. The 233 MB WASM app loads only when the user presses **Load OpenCADStudio
workspace** or starts a handoff. The iframe uses `/app/?embed=1&automation=1`;
`embed=1` skips service-worker registration inside the iframe and `automation=1`
enables OpenCADStudio's documented web control API.

The panel shows an explicit license notice (`data-testid="ocs-license-notice"`):
OpenCADStudio v2026.52, GPL-3.0-or-later (GNU GPL v3.0 or later), a link to the
pinned upstream source tree, the release commit, a link to `/app/LICENSE`, and
the `third_party/opencadstudio/LICENSE` path. The root
[`THIRD-PARTY-NOTICES.md`](../THIRD-PARTY-NOTICES.md) repeats the notice and
source offer for redistributed copies.

Real drawing handoff is implemented in `src/lib/ocsHandoff.ts`:

- **Saved sketch -> OpenCADStudio:** the **Send sketch to OpenCADStudio** button
  reads the latest saved `aeroforge.cad.latestSketch.v1` document, validates it,
  exports DXF with `exportSketchDxf`, and sends
  `{protocol: 1, op: "open", request_id, name, data_base64}` through the
  iframe's `window.ocsControl.request`. OpenCADStudio opens it as a new editable
  drawing.
- **Verified job artifact -> OpenCADStudio:** the panel lists artifacts from
  `aeroforge.cad.latestJob.v1`. For each `.dxf`/`.dwg` artifact, clicking the
  handoff button fetches bytes through `downloadVerifiedArtifact` (with the same
  job service auth headers and manifest SHA-256 check used by Export), then
  sends the same `open` control request. STEP, STL, JSON, and other artifacts
  are shown as drawing-only and are not sent, because the web parser rejects
  `.step` and `.stl` with `Unsupported file format`.
- Handoff is one-way. Edited OpenCADStudio drawings are saved inside the
  embedded workspace; AeroForge does not import them back into its sketch
  store.

The unverified backend sidecar bridge is kept out of the running app.
`production_app.py` does not create or pass a `CadEditorBridge`;
`production_api.py` registers `/v1/cad/editor/*` only when a test caller
explicitly passes a bridge; `CADEditorPanel` is not mounted in
`App.production.tsx` or `CADAgentPanel.tsx`. Keep it out until the bridge passes
a round-trip test against a real pinned OpenCADStudio binary.

## Verified on 2026-12-23

- **Browser test:** `e2e/opencadstudio-handoff.spec.ts` passed in the
  `production` Playwright project (test 23.9 s; run 42.3 s). It:
  1. checked the explicit GPL notice text and links;
  2. created a saved sketch in CAD Studio and handed it off as editable DXF to
     the embedded OpenCADStudio v2026.52 WASM workspace;
  3. served a manifest-verified `wedge.dxf` job artifact through a stubbed
     same-origin job service, checked the bearer/project auth headers, and
     handed it off as a second editable drawing;
  4. ran `LINE 500,500 620,540` inside the embedded workspace, moved handle 86
     with `entities_transform` by `[25, -15, 0]`, and verified through `query`
     that the line changed from `[500,500] -> [620,540]` to
     `[525,485] -> [645,525]`.
  The test skips with an install hint when `/app/VERSION.json` is absent.
- **Unit tests:** `src/lib/ocsHandoff.test.ts` and
  `src/components/cad/OpenCADStudioWorkspace.test.tsx` passed (11 tests).
- **Full frontend checks:** `npm run typecheck` passed; `npm run lint` passed
  with 3 pre-existing `CADJobPanel.tsx` warnings; `npm test` passed with 639
  passed and 4 skipped; `npm run build:production` passed (696.70 kB single-file
  bundle); `node scripts/generate-static-headers.mjs --check` passed.
- **Python isolation checks:** `test_cad_editor_bridge.py` and
  `test_production_app_contract.py` passed with 19 tests run and 1 skipped.
  Bridge route contract tests pass when a test explicitly passes a bridge; the
  production app test asserts `/v1/cad/editor/*` is not registered there.
- **HTTP smoke:** `/`, `/app/`, `/opencadstudio/`, `/app/VERSION.json` returned
  200; the WASM asset returned `application/wasm`; `/app/LICENSE` is served from
  the fetched build.

## Verified on 2026-12-24

- **Asset fetch:** `npm run fetch:opencadstudio-web` downloaded the pinned
  109,257,693-byte archive, verified SHA-256
  `4b3b8a747e2970527df5ad51bea52fed85b5c7d8d705d5e665d6aa0b2b8797e4`, and
  extracted 304 MB to `vendor/opencadstudio-web/`.
- **Asset verification:** `npm run verify:production-assets` passed for the
  CADAM/OpenSCAD runtime, Solidcraft catalog, OpenCADStudio web build, and root
  notices.
- **Static-preview smoke:** with `dist-production/` present,
  `node scripts/serve-static.mjs --dir=dist-production --port=4199` served `/`,
  `/app/VERSION.json`, and `/opencadstudio/VERSION.json` with HTTP 200; the
  version files returned `application/json; charset=utf-8`.

## Limits and follow-ups

- Drawing and editing in the browser test use OpenCADStudio's live control API
  (`run` and `entities_transform`) inside the real iframe, not pointer input on
  its canvas. A manual pointer check is still useful.
- AeroForge sketch and artifact handoff is one-way and drawing-only. STEP/STL
  artifacts still need OpenCADStudio desktop or another importer; no automatic
  return path from OpenCADStudio edits into AeroForge exists.
- The web build has no native desktop plugins. Desktop-only features (native
  plugins, full LISP IDE, external REST/MCP automation) need the desktop app and
  the still-unverified backend bridge.
- The extracted binaries are not committed. Keep the GPL-3.0-or-later license
  text, copyright notices, and source offer with any redistributed copy; see
  `THIRD-PARTY-NOTICES.md` and `third_party/opencadstudio/NOTICE.md`.
- The block controls and paper-space plot panel were checked by unit/SSR tests
  only, not by clicking every control in a browser.
