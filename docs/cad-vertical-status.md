# CAD vertical status

**Status date:** 2026-12-22
**Branch:** `freebuff/cad-vertical`

This branch implements a deterministic, constrained parametric CAD vertical on
the existing pinned CadQuery 2.5.2 / OpenCascade and Gmsh 4.13.1 stack. The
local path now runs end to end: typed request or deterministic prompt -> job
API -> `cad-parametric` engine -> CadQuery geometry -> STEP re-import QA ->
STEP/DXF/STL exports -> tag-driven Gmsh mesh -> manifest -> hash-verified
downloads in the browser. The durable PostgreSQL API/worker publication path is
also covered by tests. It does not add FreeCAD and does not claim
general-purpose CAD.

## Implemented in this branch

- **Typed CAD contract**: schema `aeroforge.cad-request.v1` for two
  deterministic templates: `wedge-2d` and `mounting-bracket-3d`. Unknown
  fields, non-finite values, and out-of-range or inconsistent dimensions fail
  closed.
- **Parametric builders**: real CadQuery geometry for the 2-D verification
  wedge and a 3-D mounting bracket with through-holes and corner fillets. Each
  build returns expected dimensions and stable tag descriptors.
- **CAD adapter and QA** (`cad_adapter.py`): exports STEP, re-imports it through
  CadQuery/OpenCascade, and checks shape validity, bounds, area or volume, and
  one-to-one tag matching. It writes `geometry-qa.json` and a `faces.json`
  schema `aeroforge.geometry.v2` sidecar. Deterministic exports include STEP,
  DXF for the planar wedge, and STL for the 3-D bracket. The existing
  `build_step(outdir, theta_deg=...)` wedge entrypoint remains compatible for
  the external wedge pipeline.
- **Tag-driven Gmsh meshing** (`gmsh_adapter.py`, `mesh.py`): verifies the STEP
  hash and sidecar tags, maps mesher entities from recorded geometry
  descriptors instead of bounding-box guesses, and supports the 2-D wedge SU2
  mesh plus 3-D tetrahedral mesh quality/tag gates. The MSH 2.2 SU2 converter
  still accepts only first-order 2-D triangles.
- **Deterministic natural-language CAD intent** (`cad_intent.py`): parses
  supported prompts into the typed CAD request, records parsed text and
  defaults, and rejects unknown or ambiguous requests. It is not an LLM and
  never executes generated code.
- **CAD job engine** (`cad_runner.py`, `engines.py`, migration `004`): registers
  `cad-parametric` alongside `su2-wedge`. The runner builds CAD, runs STEP QA,
  runs tag-driven Gmsh meshing (wedge 2-D or bracket 3-D tetrahedra), and
  publishes all manifest-declared artifacts (STEP, DXF/STL, `faces.json`,
  `geometry-qa.json`, MSH, `mesh-gate.json`, and wedge SU2 mesh) through the
  durable job/worker contract.
- **Local API and browser UI**: the local harness accepts both `su2-wedge` and
  `cad-parametric` jobs. `POST /v1/cad/intent` exposes the deterministic prompt
  parser; the CAD Agent panel in the extended demo build has a CAD Job panel
  that parses prompts, submits typed jobs through the same-origin SSE transport,
  displays STEP QA and mesh gate results, and downloads artifacts with SHA-256
  verification. It calls no LLM and executes no model-written code.
- **CI coverage**: the `integration-contracts` job installs the Ubuntu GL/X11
  libraries needed to import CadQuery and Gmsh, verifies the imports, and runs
  the full Python integration suite including the new CAD contract, adapter,
  mesh, intent, and runner tests.

## Verified

- CadQuery 2.5.2 and Gmsh 4.13.1 imports were confirmed in this sandbox on
  2026-12-22 with the required shared libraries provided through
  `LD_LIBRARY_PATH` (no system packages were installed).
- Full Python integration suite: **188 tests passed** with a disposable
  PostgreSQL 16 instance and migration `004_cad_engine.sql` applied (re-run
  2026-12-22 after the SU2 calibration and smoke-verifier update). This
  includes real CadQuery geometry generation, STEP re-import QA, DXF/STL export
  checks, tag-driven Gmsh 2-D/3-D meshing, prompt parsing, local harness CAD
  jobs, `cad-parametric` runner publication, engine registry, worker, and
  API/store contracts.
- Durable PostgreSQL path: authenticated production API submit ->
  `DurableWorker` -> solver-pod-style subprocess running the real engine ->
  manifest publication -> artifact store -> API downloads for both `wedge-2d`
  and `mounting-bracket-3d`. A failed CAD build registers no artifacts.
- Frontend: full test suite passed (**519 tests passed, 4 skipped** on
  2026-12-22); `npm run typecheck` and `npm run lint` passed. Demo and production
  builds, production profile check, production bundle check, static header
  check, and staged-release checksums passed for `cad-studio-v2`.
- Production Playwright spec passed locally on 2026-12-22 (26.2 s) against the
  generated CSP headers: five-section navigation, CAD Studio prompt and
  localStorage sketch, geometry preview, export enablement, wedge verification
  exit criterion, inline worker with zero errors, and zero CSP/page errors.
  The demo worker-fallback spec also passed locally.
- Browser end-to-end check on 2026-12-22 (local API + Vite dev proxy + cloud
  browser): a typed wedge at 12 degrees, the default mounting bracket, and the
  prompt `make a 2D wedge with a 11 degree ramp` all produced succeeded jobs.
  The panel displayed `STEP QA passed` and `Mesh gate passed`. Downloading
  `wedge.step` reported `hash verified` and the artifact bytes matched the job
  manifest. The bracket job listed `part.step`, `part.stl`, `part.msh`,
  `faces.json`, `geometry-qa.json`, and `mesh-gate.json`.
- CAD Studio / Geometry / Export browser check on 2026-12-22 (production build
  and demo build): the prompt `rectangle 120 x 80 at 10, 20` created one
  rectangle (`applied 1 operation(s)`), persisted `aeroforge.cad.latestSketch.v1`,
  produced DXF/SVG/JSON downloads, and appeared in Geometry (`1 rectangle`,
  bounds X 10..130, Y 20..100 mm) and Export. A `make a 2D wedge with a 11 degree
  ramp` job succeeded (`STEP QA passed`, `Mesh gate passed`, 2733 nodes, min
  angle 39.6 deg); Geometry/Export loaded the manifest artifacts and the Export
  download of `wedge.step` completed after manifest SHA-256 verification.
- Cross-agent end-to-end check on real adapter output: the wedge produced
  `wedge.step`, `wedge.dxf`, `faces.json`, and `geometry-qa.json`, then Gmsh
  produced `wedge.msh` and `wedge.su2` with all four tags (361 nodes, 635
  triangles, minimum angle 43.8°). The bracket produced `part.step`,
  `part.stl`, `faces.json`, and `geometry-qa.json`, then Gmsh produced a 3-D
  tetrahedral `part.msh` with `base_bottom`, `base_top`, `outer_wall`, and
  `mounting_holes` face groups (1,500 elements, minimum minSICN 0.277).
- The legacy `build_step(outdir, theta_deg=...)` wedge entrypoint and the
  wedge component layout remain compatible with `run_wedge_pipeline.sh` and
  existing mesh tests.

## Update 2026-12-22 — CAD Studio, calibration, and release profile

- **Production profile expanded to `cad-studio-v2`**: Mission Control, Wedge
  Verification, CAD Studio, Geometry, and Export are now in the production
  build (`docs/adr-002-cad-studio-v2.md`). CAD Studio is an original browser
  sketch workspace with typed agent control, undo/redo, layers, snap, DXF/SVG/
  JSON import-export, and `window.aeroforgeCadStudio` host API. Geometry and
  Export panels are wired to real saved sketches and manifest-verified CAD job
  artifacts; they are no longer previews. External engine execution remains
  disabled in the static release, so CAD job downloads need a connected
  same-origin job service.
- **Unstructured su2 wedge calibrated**: the pipeline now uses an
  unstructured-specific config (MUSCL + Van Albada, CFL 2) and a calibrated
  extractor. The 0.04 m grid converged at residual `-8.02496` with beta error
  `+1.37%` and pressure-ratio error `+1.19%`; the 0.02 m grid converged at
  `-8.00198` with errors `+0.79%` and `+1.10%`. Topology, residual, and physics
  gates passed on both grids; the matrix remains blocked only on missing
  immutable runner identity. Evidence: `docs/unstructured-wedge-run-2026-12-22.md`.
- **OpenCADStudio research**: full findings and the integration decision are in
  `docs/cad-studio-research.md`. The GPL-3.0 web bundle is 104 MB zipped with a
  223 MB WASM file; it was not bundled. The original Studio borrows the useful
  command-bus and host-API pattern.
- **Same-origin job service wiring (2026-12-22):** the production API now
  exposes authenticated `POST /v1/cad/intent` with OIDC bearer, single-project
  `X-Project-ID`, engineer/admin role, and PostgreSQL project-membership checks
  plus audit events. The CAD Job, Geometry, and Export panels use a shared
  host adapter (`window.aeroforgeJobService`) in `src/lib/jobService.ts`; the
  production build fails closed and disables CAD job actions when no adapter is
  supplied, while the demo build keeps the local dev proxy. Deployment steps,
  proxy routing, and gates are in `docs/same-origin-job-service.md`.

## Update 2026-12-23 — part preview, editable parameters, OpenCADStudio plugin assessment

- **Preview:** the CAD Job panel now shows a preview of the created part after the
  job succeeds. The 3-D mounting bracket uses the manifest-verified `part.stl`
  wireframe when the hash checks pass; the 2-D wedge and a bracket without a
  loaded STL use an SVG parametric preview derived from the saved parameters,
  clearly labelled as not the manifest artifact. The Geometry panel uses the
  same preview component.
- **Editable saved part:** the latest job record now stores the submitted typed
  parameters (`aeroforge.cad.latestJob.v1`). The CAD Job panel restores the last
  part's template and inputs on mount, so the user can change the fields and
  resubmit to create a new revision. Malformed stored parameters fail closed and
  leave defaults in place.
- **OpenCADStudio plugin assessment:**
  `docs/opencadstudio-plugin-integration.md` compares a same-origin desktop
  sidecar bridge, a separate `/app/` web iframe, a native Rust plugin, and
  bundling. Recommended: optional sidecar bridge through the same-origin API;
  no OpenCADStudio binary or plugin is bundled. GPL-3.0 review and binary
  pinning remain gates.
- **Editor bridge and panel (Phase 1 toward parity, not mounted):**
  `cad_editor_bridge.py` adds optional, fail-closed bridge logic that proxies an
  allowlisted edit session to a loopback OpenCADStudio REST sidecar with the
  existing OIDC, project, role, membership, and audit gates. `CADEditorPanel.tsx`
  and `cadEditorService.ts` exist as isolated client code. They were tested only
  with a fake OpenCADStudio REST server. On 2026-12-23 the panel was unmounted
  from both app views, `production_app.py` was returned to its pre-bridge state,
  and `production_api.py` registers `/v1/cad/editor/*` only when a test caller
  explicitly passes a bridge. Keep it out of the app until it is tested against
  a real pinned OpenCADStudio binary. Parity roadmap:
  `docs/cad-editor-parity-plan.md`; kernel options: `docs/cad-kernel-options.md`.

## Update 2026-12-23 — OpenCADStudio assets, CAM plan, and 2-D FEA check

- **OpenCADStudio reference assets:** ten unmodified reference files are vendored
  under `third_party/opencadstudio/` from upstream commit
  `c7165823ef078bdf88359cefcdc5b3467cd27bee` (including the GPL-3.0 LICENSE,
  REST OpenAPI spec, automation docs, plugin architecture, and plugin registry).
  The Rust workspace and the ~300 MB web/WASM build are not copied or compiled.
  See `docs/opencadstudio-adopted-assets.md`. Bridge REST route assumptions were
  checked against the copied OpenAPI spec; `open` and `new` rely on the generic
  OpenCADStudio op passthrough and still need staging validation.
- **CAM slice:** `src/lib/cam.ts` and `src/components/cam/CAMPanel.tsx` generate
  deterministic 2.5D profile and hole toolpaths plus generic G-code from the
  latest saved CAD part (or the default mounting bracket). Bracket profiles are
  offset outward by the tool radius; holes are rejected when the tool is too
  large. The 2-D wedge has a concave corner, so its toolpath follows the outline
  with an explicit no-cutter-compensation warning. Output is not post-processed
  or machine-validated.
- **FEA slice:** `src/lib/feaPlate.ts` and `src/components/fea/FEAPanel.tsx` run
  a deterministic 2-D plane-stress cantilever-triangle finite-element check with
  a beam-theory comparison and 5% agreement gate. A slender 120 × 20 × 6 mm steel
  strip gives 0.066189 mm tip deflection against 0.068571 mm beam theory (3.47%
  difference). It is a simplified strip check; holes, fillets, 3-D bending,
  contact, and plasticity are not modelled, and it is not certified FEA.
- Both panels are mounted beside the CAD Job panel in the production and demo
  views and read the latest saved CAD part, so a resubmitted CAD part updates
  the CAM plan and FEA inputs.

## Update 2026-12-23 — CAD-first parity slice

- **Object snaps:** `src/lib/cadSnap.ts` adds endpoint, intersection, midpoint,
  center, quadrant, and nearest snaps with a canvas marker. The CAD Studio
  toolbar has an Object snap toggle; pointer placement uses object snap first,
  then the grid snap. Ellipse curves support center and quadrant snaps only.
- **Ellipse and spline entities:** `cadSketch.ts` now supports `ellipse` and
  `spline` entities with validation, bounds, measurement, move/delete,
  undo/redo, JSON/SVG export, and DXF ELLIPSE/SPLINE export and import. The
  studio adds Ellipse and Spline tools, `cadStudioAgent` adds typed ops and
  deterministic prompts, and Geometry preview renders both entity types. DXF
  spline knots use a simple clamped approximation; partial DXF ellipses import
  as polyline approximations.
- **Command line:** `src/lib/cadCommandLine.ts` parses AutoCAD/OpenCADStudio-style
  commands and aliases (LINE, PLINE, RECTANGLE, CIRCLE, ARC, TEXT, DIMENSION,
  ELLIPSE, SPLINE, MOVE, ERASE, LAYER NEW, UNDO, REDO, STATE, PROMPT, EXPORT)
  and runs them through `window.aeroforgeCadStudio`. `CADCommandLinePanel` is
  mounted beside CAD Studio in production and demo views. It is a typed subset,
  not the full 701-command OpenCADStudio command set; MOVE and ERASE take entity
  ids or ALL because the host API does not expose selection.
- **Shaded 3D mesh viewer:** `CADArtifactViewer` now uses Canvas 2D with shaded
  and wireframe modes, perspective and orthographic projection, orbit drag,
  wheel zoom, depth sorting, and a reset view. It is a mesh preview only, not a
  certified geometry viewer. Not checked in a live browser.
- **Parity matrix:** `docs/cad-parity-matrix.md` records the sourced
  OpenCADStudio CAD surface (701 commands, 14 2D snap modes, entity/format/
  solids coverage) against AeroForge and lists the next five CAD slices. The
  command reference is vendored at
  `third_party/opencadstudio/docs/commands-reference.md`.

## Update 2026-12-23 — embedded OpenCADStudio web workspace, blocks, paper-space plot

- **Real OpenCADStudio web workspace:** `OpenCADStudioWorkspace.tsx` embeds the
  pinned OpenCADStudio v2026.52 web build (asset SHA-256
  `4b3b8a747e2970527df5ad51bea52fed85b5c7d8d705d5e665d6aa0b2b8797e4`, 109,257,693
  bytes) as a same-origin lazy iframe at `/app/?embed=1`. The fetch script
  stores assets under gitignored `vendor/opencadstudio-web/`; Vite dev/preview
  and `scripts/serve-static.mjs --ocs-dir` serve them with their own headers.
  The app CSP adds `frame-src 'self'`. This gives the web build's DWG/DXF, 3D
  solid, STEP, hatch, layout, and command features inside AeroForge; the desktop
  plugins and REST/MCP sidecar still need the separate bridge. Not bundled in
  the single-file release. Docs: `docs/opencadstudio-web-embed.md`.
- **Blocks:** imports, block definitions, inserts, and explode are supported
  in the CAD Studio model, agent API, canvas, and Geometry preview. Blocks are
  single-level; nested blocks are rejected. DXF export flattens inserts, and
  DXF import does not rebuild block definitions. Object snaps skip insert
  entities.
- **Layouts and plot:** `src/lib/cadLayout.ts` and `CADLayoutPanel.tsx` provide
  paper-space sheet presets (A4/A3/Letter), fixed or fit scales, color/
  monochrome/lineweight styles, title block fields, viewport clipping, and SVG
  and minimal vector PDF 1.4 export from the latest saved sketch. This is not
  full DWG paper space or CTB/STB plot styles; geometry is stroked, not filled.
- **Verified in a browser on 2026-12-23:** `e2e/opencadstudio-handoff.spec.ts`
  passed in the production Playwright project (test 23.9 s; run 42.3 s). It
  checked the explicit GPL notice, handed off a saved sketch as editable DXF,
  handed off a manifest-verified `wedge.dxf` job artifact with auth headers,
  then drew `LINE 500,500 620,540` and moved it by `[25, -15, 0]` inside the
  embedded OpenCADStudio v2026.52 WASM workspace, confirming the line moved to
  `[525,485] -> [645,525]` via `query`. Drawing/editing used the live OCS control
  API inside the iframe, not pointer clicks on its canvas. Block controls and
  plot export were still checked by unit/SSR tests and the production build
  only, not by clicking through every control.
- **License notices (2026-12-23):** added explicit OpenCADStudio
  GPL-3.0-or-later notices, pinned source/commit links, and `/app/LICENSE`
  links in the workspace UI and root `THIRD-PARTY-NOTICES.md`; updated
  `third_party/opencadstudio/NOTICE.md`. No legal review was performed.
- **Workspace handoff (2026-12-23):** `src/lib/ocsHandoff.ts` and
  `OpenCADStudioWorkspace.tsx` send the saved sketch as DXF and
  manifest-verified DXF/DWG job artifacts to the embedded workspace through
  OpenCADStudio's `{protocol:1, op:"open", name, data_base64}` control request.
  STEP/STL artifacts are not accepted by the web parser and are labelled
  download-only. An end-to-end Playwright test covers both handoffs and draws
  and moves a line in the embedded workspace. See
  `docs/opencadstudio-web-embed.md`.
- **Bridge isolation (2026-12-23):** `CADEditorPanel` was removed from both app
  views and `production_app.py` was returned to its pre-bridge state.
  `production_api.py` mounts editor routes only when a test caller explicitly
  passes a bridge, so `/v1/cad/editor/*` is not present in the running app. The
  bridge module and isolated route tests remain for later staging validation
  against a real OpenCADStudio binary.

## Pending or unverified

- The updated CI workflow has not been executed on GitHub Actions for this
  branch unless a run URL is recorded in the release notes. Its Ubuntu package
  list and workflow syntax were checked locally only.
- A real-cluster solver-pod run is still required (kind/cluster smoke); local
  tests exercise the durable API/worker and a solver-pod-style subprocess, not
  cluster scheduling, NetworkPolicy enforcement, or a deployed image digest.
- The unstructured wedge matrix requires a reviewed immutable runner identity
  and image digest before the overall matrix can report `PASSED`; do not invent
  those values.
- The natural-language parser is deterministic and covers the documented
template grammar only. CAD Studio prompt parsing is local-browser deterministic;
no LLM is called and no model-written code runs.
- A deployed OIDC identity provider, same-origin reverse proxy, and configured
  host adapter have not been exercised in this sandbox. The adapter and backend
  authorization are covered by unit and PostgreSQL API tests; a staging browser
  check must follow `docs/same-origin-job-service.md` before claiming external
  CAD jobs work in a deployed environment.
- OpenCADStudio is not committed or included in the AeroForge single-file
  release. The optional web build is fetched separately into gitignored
  `vendor/opencadstudio-web/`; explicit GPL-3.0-or-later notices are in
  `THIRD-PARTY-NOTICES.md` and the workspace UI. No legal review was performed.

## Deliberate boundaries

- Templates are deterministic and constrained; this is not arbitrary STEP
  import, free-form feature trees, assemblies, engineering drawings, GD&T, or
  tolerance analysis.
- STEP/DXF/STL are supported for the implemented templates. IGES, BREP, OBJ,
  glTF, OpenFOAM, VTK, and PDF remain unsupported.
- Gmsh is GPLv2+ with a linking exception; commercial distribution of a
  closed-source image needs licence review. CadQuery/OpenCascade and other
  dependency licences still require the existing counsel review.
- No physics validation, certification, or production deployment claim is
  added by this CAD vertical.

## Local checks

On Debian/Ubuntu, install the shared libraries before running CAD tests:

```bash
sudo apt-get install -y --no-install-recommends \
  libgl1 libglu1-mesa libopengl0 libxrender1 libxext6 libsm6 \
  libxft2 libfontconfig1
```

```bash
python -m unittest discover -s integration/tests -v
```

In a sandbox where libraries were extracted to a temporary directory, prefix
the command with `LD_LIBRARY_PATH=<extracted-lib-dir>`.
