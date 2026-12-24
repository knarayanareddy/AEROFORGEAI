# OpenCADStudio adopted assets

**Status date:** 2026-12-24
**Upstream:** https://github.com/HakanSeven12/OpenCADStudio
**Pinned commit:** `c7165823ef078bdf88359cefcdc5b3467cd27bee` (HEAD on 2026-12-23)
**Local copy:** [`third_party/opencadstudio/`](../third_party/opencadstudio/NOTICE.md)
**License:** GPL-3.0-or-later (upstream `LICENSE` is copied beside the assets).
The AeroForge owner states that a licence agreement with the CADAM and
OpenCADStudio maintainers is in place (reaffirmed 2026-12-24) and that the
OpenCADStudio license situation is handled; no legal review was performed here,
and no upstream code is compiled into the AeroForge single-file browser bundle.
Explicit notices are in the root
[`THIRD-PARTY-NOTICES.md`](../THIRD-PARTY-NOTICES.md) and the workspace UI.

## What was taken and why

The intake keeps small text/spec assets that AeroForge can use now or in the
next parity phases. The full Rust workspace, UI, and fonts were not copied. The
roughly 300 MB web/WASM build is not copied into git; it is fetched separately
by `npm run fetch:opencadstudio-web` into gitignored `vendor/opencadstudio-web/`
for the embedded workspace. The fetch writes `VERSION.json` and
`SOURCE-OFFER.txt` and copies `THIRD-PARTY-NOTICES.md` beside the upstream
`LICENSE`; `npm run verify:production-assets` checks those files.

| Asset | Use in AeroForge |
| --- | --- |
| `third_party/opencadstudio/LICENSE` | GPL-3.0 license text and attribution for the copied assets. |
| `src/rest_openapi.json` | Machine-readable OpenAPI 3 description of the OpenCADStudio loopback REST surface. Reference for the `/v1/cad/editor` bridge and browser client contract, and for future typed client generation. |
| `docs/automation/API-SPEC.md` | Authoritative automation ops, envelopes, error codes, and caps (including `open`, `new`, `save`, `state`, `entities`, `transform`, `undo`, `redo`). Used to verify bridge calls and staging expectations. |
| `docs/automation/README.md` | REST/MCP/headless modes, managed mode (`OPENAEC_BEHEERD`), and route walkthroughs. |
| `docs/automation/native.md` | Native transport startup and limits for a future desktop sidecar. |
| `docs/automation/web.md` | Web control API notes used by the separate `/app/` iframe option and its sketch/artifact handoff. |
| `docs/plugin-architecture.md` | Native out-of-process plugin model, API versioning, and marketplace behavior for future plugin work. |
| `docs/plugin-template/plugin.toml` | Minimal native plugin manifest example and required compatibility fields. |
| `plugins/registry.json`, `plugins/README.md` | Curated plugin registry format and example entries. |

## What was not taken

- **Rust kernel, UI, and crates.** AeroForge has no Rust toolchain in this
  sandbox and the browser release is a static single-file React bundle. The
  full workspace also includes large assets and a GPL-3.0 codebase that would
  need an explicit build and license decision.
- **Web/WASM release bundle in git.** Upstream v2026.52 is about 104 MiB zipped
  and 300 MB unzipped with a 223 MB WASM binary. It takes over the page and has
  no React mounting API. It stays a separately fetched optional app in
  gitignored `vendor/opencadstudio-web/`, not a bundled asset.
- **Fonts, icons, locales, test fixtures, and the full documentation site.**
  Not needed for the current interface work.

## Bridge contract check against the copied spec

The `/v1/cad/editor` bridge in
`integration/aeroforge_integration/cad_editor_bridge.py` is **not mounted in the
running production app** until it is tested against a real pinned OpenCADStudio
binary. `production_api.py` registers its routes only when a test caller
explicitly passes a bridge, and `production_app.py` does not pass one. The
isolated bridge calls these OpenCADStudio REST paths under `/api/v1`:

| Bridge call | Method | In `rest_openapi.json`? | Notes |
| --- | --- | --- | --- |
| `ready` | GET | Yes: `GET /api/v1/ready` | Version, session id, active document id. |
| `state` | GET | Yes: `GET /api/v1/state` | Used for the session state summary. |
| `entities/transform` | POST | Yes: `POST /api/v1/entities/transform` | Move transform for allowlisted handles. |
| `entities` | POST | Yes: `POST /api/v1/entities` | Create allowlisted entity types. |
| `undo` / `redo` | POST | Yes: `POST /api/v1/undo`, `POST /api/v1/redo` | One undo step per call. |
| `save` | POST | Yes: `POST /api/v1/save` | Writes the export to a new server-chosen path. |
| `open` | POST | No explicit path; generic `POST /api/v1/{op}` exists | Documented as an automation op in `API-SPEC.md` (`{"op":"open","path":...}` is the automation op; REST passthrough is `POST /api/v1/open`). Needs staging against a pinned binary. |
| `new` | POST | No explicit path; generic `POST /api/v1/{op}` exists | Documented automation op (`new`, optional `template`). Used on session close. Needs staging against a pinned binary. |

Result: six of eight bridge calls map to explicit OpenAPI operations. `open`
and `new` rely on the documented generic passthrough route
`POST /api/v1/{op}` and the automation op list in `API-SPEC.md`; they are not
listed as explicit paths in `rest_openapi.json`. The bridge's existing URL
construction (`{base}/open`, `{base}/new`) matches that passthrough shape.
This was checked against the copied spec and docs only. No OpenCADStudio binary
was run.

Also noted in the copied spec: `GET /api/v1/capabilities` exists and could
improve the bridge readiness/version response later. `POST /api/v1/documents`
exists for creating documents if `new` needs a replacement path. `/api/v1/key`
and other routes exist but are intentionally not exposed by the bridge.

## Concrete next steps

1. **Staging validation:** run a pinned OpenCADStudio desktop build with
   `--http 8090` and managed mode, then exercise the bridge's `open` and `new`
   calls and the allowed edit/export operations. Record the binary SHA-256,
   version, and outputs.
2. **Readiness enrichment:** expose `editor_version` and selected capabilities
   from `GET /api/v1/ready` and `GET /api/v1/capabilities` instead of only the
   version string.
3. **Entity vocabulary:** use the copied `API-SPEC.md` entity operations and
   `rest_openapi.json` models to expand the bridge's typed edit allowlist
   beyond `Line`/`Circle`/`LwPolyline`/`Text` once each entity is tested.
4. **Release notices:** the root-level `THIRD-PARTY-NOTICES.md` now records the
   OpenCADStudio GPL-3.0-or-later notice, pinned source, and license-text paths.
   The repo still has no project-level `LICENSE` file; any distribution that
   includes fetched OpenCADStudio assets must carry the GPL-3.0 text and source
   offer with them.
5. **Plugin path:** use `docs/plugin-architecture.md` and the plugin template
   for a separate optional Rust plugin repository later; no plugin crate is
   part of this workspace.

## Sources

- OpenCADStudio repository: https://github.com/HakanSeven12/OpenCADStudio
- Copied OpenAPI spec: [`third_party/opencadstudio/src/rest_openapi.json`](../third_party/opencadstudio/src/rest_openapi.json)
- Copied automation docs: [`third_party/opencadstudio/docs/automation/`](../third_party/opencadstudio/docs/automation/README.md)
- Copied plugin docs: [`third_party/opencadstudio/docs/plugin-architecture.md`](../third_party/opencadstudio/docs/plugin-architecture.md)
- Local bridge: [`integration/aeroforge_integration/cad_editor_bridge.py`](../integration/aeroforge_integration/cad_editor_bridge.py)
- Prior assessment: [`docs/opencadstudio-plugin-integration.md`](opencadstudio-plugin-integration.md)
