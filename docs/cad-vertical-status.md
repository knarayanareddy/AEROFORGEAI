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

- **Typed CAD contract**: schema `aeroforge.cad-request.v1` for six
  deterministic templates: `wedge-2d`, `mounting-bracket-3d`, `flange-3d`,
  `general-3d`, `step-import-3d`, and `assembly-3d`. Unknown fields, non-finite
  values, and out-of-range or inconsistent dimensions fail closed.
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
- Flange template check on 2026-12-23: a 120 mm × 8 mm `flange-3d` with a
  40 mm center bore and 6 × 8 mm bolt holes passed STEP re-import QA, produced
  `flange.step`, `flange.stl`, `flange.msh`, and `flange.gcode`, and carried
  the tags `base_bottom`, `base_top`, `outer_wall`, `center_bore`, and
  `mounting_holes` (6). CAM produced `drill_bolt_holes`, `pocket_center_bore`,
  and `profile_outer` with one tool change per tool. Focused tests passed in
  the sandbox; full CI and browser interaction for the new fields were not run
  in this pass.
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
- **Shaded 3D mesh viewer:** `CADArtifactViewer` uses Canvas 2D with orbit drag,
  wheel zoom, depth sorting, and a reset view. The later Solidcraft-themed
  viewer replaces the earlier wireframe/perspective-toggle controls (see the
  2026-12-23 engine integration update). It is a mesh preview only, not a
  certified geometry viewer.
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

## Update 2026-12-23 — independent CAM toolpaths and G-code

- **Pure-Python CAM stage added** (`integration/aeroforge_integration/cam_adapter.py`):
  it reads the validated CAD request and `faces.json` geometry metadata, checks
  template/dimension/QA/bounds consistency, and writes a deterministic
  `cam-plan.json` (`aeroforge.cam-plan.v1`) plus `wedge.gcode` or `part.gcode`.
  It has no OpenCADStudio dependency and adds no new package.
- **Template toolpaths**: `wedge-2d` uses a 3 mm end mill outer profile with
  3 mm maximum stepdown through an assumed 6 mm plate. `mounting-bracket-3d`
  drills the four mounting holes with a diameter-matched drill, then profiles
  the rounded outer contour with the 3 mm end mill. The profile tool centre
  path is offset outward by the 1.5 mm tool radius. G-code is in millimetres;
  Z=0 is the stock top and cutting depths are negative.
- **Pipeline publication**: the `cad-parametric` runner publishes
  `wedge.gcode`/`part.gcode` (`text/x-gcode`) and `cam-plan.json`
  (`application/json`), and records a `cam` summary in `manifest.json`. A
  failed CAM check fails the job without publishing a manifest.
- **Optional per-job CAM settings**: a CAD request can include an optional
  `cam` object with `stock_thickness_mm`, `tool_diameter_mm`, `feed_mm_min`,
  `plunge_mm_min`, and `spindle_rpm`. The contract rejects unknown fields,
  out-of-range values, non-whole spindle speeds, and bracket stock thickness
  that does not match `thickness_m`. The resolved settings are recorded in
  `cam-plan.json`, and the CAD Job panel shows optional inputs that leave
  blank fields at the defaults.
- **UI**: the CAD Job panel loads and hash-verifies `cam-plan.json` and shows a
  CAM gate with operation count, tool count, and estimated cut length. The
  G-code and CAM plan also appear in the existing manifest-declared artifact
  lists.
- **Verified locally on 2026-12-23**: `test_cam_adapter.py` (5 tests),
  `test_cad_runner.py` (6 tests), and `test_local_cad_job.py` (4 tests) passed
  with the pinned CadQuery/Gmsh environment; focused frontend tests and
  typecheck passed for the CAD Job panel. Optional CAM override tests were added
  to the contract, CAM adapter, runner, and frontend request suites. Full GitHub
  Actions CI for this change has not been run in this workspace. Design,
  assumptions, settings, and limits: `docs/cam-initial-feature.md`.

## Update 2026-12-23 — `flange-3d` template and flange CAM

- **New `flange-3d` server template** in `cad_templates.py`, with schema
  parameters `outer_diameter_m`, `thickness_m`, `bore_diameter_m`,
  `bolt_circle_diameter_m`, `bolt_hole_diameter_m`, and whole-number
  `bolt_hole_count` (3–12). The contract enforces bore < bolt circle < outer,
  at least 0.5 mm of web between the bore and bolt holes, at least 0.5 mm of
  outer edge margin, and at least 0.5 mm between adjacent holes.
- **Real 3-D geometry**: a cylindrical flange with a through center bore and
  a circular bolt-hole pattern. STEP re-import QA and tagged faces use
  `base_bottom`, `base_top`, `outer_wall`, `center_bore`, and
  `mounting_holes` (one face per bolt hole). Artifact stem is `flange`
  (`flange.step`, `flange.stl`, `flange.msh`, `flange.gcode`).
- **Deterministic prompt parser**: a prompt that names a flange and gives an
  outer diameter and thickness is accepted. Missing bore, bolt-circle diameter,
  bolt-hole diameter, and count default to 40% of outer diameter, 75%, 8%, and
  6 holes; defaults are recorded explicitly. Non-flange fields fail closed.
- **Flange CAM**: `flange-3d` drills the bolt-hole pattern with a
  diameter-matched drill, clears the center bore with concentric circular
  `pocket` rings using the end mill, then cuts the outer circular `profile`
  offset outward by the tool radius. Stock thickness defaults to the flange
  thickness and must match when overridden. The G-code renderer emits a tool
  change only when the tool changes, and now handles `pocket` passes.
- **UI**: the CAD Job panel adds the `flange-3d` template option, millimetre
  inputs for all six parameters, client-side cross-rule validation, prompt
  parsing branch, and CAM stock-thickness placeholder. `docs` and the OpenAPI
  schema are updated.
- **Verified locally on 2026-12-23**: focused Python contract/intent/CAD/CAM/
  runner/Gmsh tests and focused frontend Vitest, typecheck, ESLint, production
  profile/bundle checks, and production build; full CI and browser interaction
  for the new flange fields are not run in this pass.

## Update 2026-12-23 — advanced CAD, drawings, and CAM

- **General CAD**: added `general-3d` (validated feature tree with box,
  cylinder, sphere, cone, extrude, revolve, sweep, and loft base features;
  optional translate/rotate; fillet, chamfer, and shell; boolean
  union/cut/intersect with inline base tools; 1–24 features),
  `step-import-3d` (base64 STEP up to 2,000,000 bytes with ISO-10303-21 header
  check, imported through CadQuery, provenance `STEP_IMPORTED`), and
  `assembly-3d` (2–12 named components with optional assembly name combined
  into a multi-solid compound, provenance `CADQUERY_ASSEMBLY_GENERATED`).
  Assembly metadata in `faces.json` records the assembly name and each
  component's `name`, `translation_m`, `rotation_deg`, `solid_count`, and
  `bounds_m`. Stems are `model`, `imported`, and `assembly`; STEP QA checks
  expected solid count and all faces are tagged `body`. The feature tree is an
  explicit JSON language, not arbitrary code.
- **Engineering drawings**: every 3-D job now generates `drawing.svg`,
  `drawing.dxf`, `drawing.pdf`, and `drawing.json` (`aeroforge.drawing.v1`)
  from real OpenCASCADE hidden-line projections (front, top, right,
  isometric) on an A3 sheet with border and title block (A0–A4 sheets, paper
  space, and custom title blocks were added in later updates). DXF is R2018
  with layers `OUTLINE`, `HIDDEN`, `DIM`, `TITLE`, `BORDER` and native ezdxf
  `DIMENSION` entities. The manifest includes a `drawing` summary. DWG writing
  is delegated to a configured external converter; with none configured,
  `dwg_supported: false` and `export_dwg` fails closed.
- **Advanced CAM and machine validation**: `general-3d`, `step-import-3d`, and
  `assembly-3d` require an explicit `cam.process`, `cam.process_parameters`,
  and `cam.machine` profile (currently `turning`, `surface_3d`,
  `indexed_4_axis`, `indexed_5_axis`, or `contour_5_axis`). Turning is a 2-axis
  profile plan; `surface_3d` is a 3-axis heightfield raster finish;
  `indexed_4_axis` is indexed 4-axis drilling; `indexed_5_axis` A/C drilling and
  linear `contour_5_axis` were added in later updates. Fixed templates keep
  2.5-D milling and can optionally validate
  G-code against a machine profile. Validation checks declared travel, rotary,
  feed, spindle, axis, and tool-change limits only; it is not collision
  simulation or machine certification. Toolpath bounds are checked against
  CAD metadata.
- **UI and defect fixes**: the CAD Job panel now exposes all six templates,
  JSON feature-tree/assembly input, STEP upload/base64, and advanced CAM
  process/parameters/machine JSON fields. Geometry selects the real STL
  artifact for flange/model/imported/assembly jobs. Browser CAM now validates
  tool types, honors profile targets, fails on stock-bound violations, and
  clears/fails GRBL multi-tool plans; pocket targets are aligned to supported
  shapes. Browser DXF import/export includes native linear/aligned DIMENSION
  entities. Browser CAM remains 2.5-D G0/G1 only; closed-polyline pocket clearing
  was added in the later parallel hardening pass.
- **Verified locally on 2026-12-23**: 93 focused Python tests passed across
  contract, intent, CAD adapter, general CAD, CAM adapter/advanced/general,
  drawing adapter, Gmsh, runner, local job, and advanced job suites; 86 focused
  frontend tests passed; `npx tsc --noEmit` and focused ESLint passed. The
  production PostgreSQL CAD tests compiled but were not run because the test
  DSN was unset; production profile check, production bundle check, and
  `npm run build:production` passed. A live local demo browser run submitted
  `general-3d` with the default feature-tree box and `surface_3d` CAM; it
  completed with STEP QA (11/11), mesh (432 elements, minimum quality 0.436),
  CAM (1 operation, 1 tool, 844.2 mm cut length), and published STEP/STL/
  drawing SVG/DXF/PDF/JSON, mesh, G-code, and CAM plan artifacts. Full CI,
  real-cluster execution, and production certification remain unverified.
  `docs/adr-003-advanced-cad-cam.md` records the scope, limits, and remaining
  gates.

## Update 2026-12-23 — parallel hardening of geometry, drawings, CAM, and DXF

- **Feature tree and assemblies**: added validated `mirror` (`xy`/`xz`/`yz`,
  optional `keep_original`), `linear_pattern` (normalized direction, spacing,
  whole count 2–24), and `circular_pattern` (X/Y/Z axis, count 2–24, optional
  partial angle). Hardened validation against self-intersecting or zero-area
  polygons, zero-volume solids, and non-intersecting boolean cuts. Assembly
  metadata now also records overall `bounds_m` and `solid_count`, and
  multi-solid STEP imports preserve their solid count through QA.
- **Drawings**: added optional top-level `drawing` request settings
  (`title`, `drawing_number`, `revision`, `material`, `sheet_size`; A3/A4 at
  that stage, A0–A2 added later) with strict validation. The drawing adapter
  supports landscape layouts,
  custom title-block rows, and output validation for SVG/PDF/DXF. Runner
  manifests and `drawing.json` record the resolved title block and sheet size.
  DWG remains optional through an external converter; no converter is bundled.
- **Server CAM**: added `indexed_5_axis` indexed A/C drilling with optional
  machine `max_c_deg`. G-code validation now parses A and C words, requires a
  5-axis profile with both rotary limits for 5-axis jobs, and rejects missing
  or exceeded limits. Existing turning, 3-D surface, indexed 4-axis, and
  fixed-template CAM remain intact.
- **Browser CAM and DXF**: closed-polyline pocket clearing now uses inward
  offset rings with a bounded core fallback and fails closed on self-
  intersecting, zero-area, or too-small geometry. The browser CAD Job panel
  exposes drawing settings and indexed 5-axis. Sketch DXF export was rewritten
  as structurally valid R2000 DXF with native aligned `DIMENSION` entities,
  blocks, tables, and handles; import rejects malformed files and preserves
  layers and old-style polylines.
- **Verified locally on 2026-12-23 after integration**: full Python suite
  **268 tests OK (29 skipped)**; full frontend suite **588 passed (4 skipped)**;
  `npm run typecheck`, `npm run lint`, profile check, production build,
  production bundle check, and static header check passed. Focused tests cover
  new pattern features, assembly metadata, drawing config and A4 output,
  indexed 5-axis limits/G-code, browser polygon pockets, and native DXF
  round-trip with an ezdxf audit. Pending at that stage: real ODA/LibreDWG
  conversion and production PostgreSQL DSN/worker (both passed later; see the
  2026-12-23 and 2026-12-24 updates), real Kubernetes cluster, deployed OIDC
  same-origin service, physical machining, and collision simulation.

## Update 2026-12-23 — production-hardening pass: modelling, drawings, CAM, and client parity

- **General CAD and assemblies**: added a `torus` base feature
  (`major_radius_m > minor_radius_m`) and a `hole` feature (`diameter_m`,
  `position_m`, optional `axis` x/y/z default z, `direction` positive/negative
  default negative, and either `depth_m` or `through=true`). `assembly-3d`
  gained optional `mates`: `coincident` and `distance` constraints between
  named components using `component_point_m`/`target_point_m` (plus `axis` and
  `offset_m` for distance). Mates resolve deterministically in dependency order
  and adjust translation only; unknown references, self-mates, and cycles fail
  closed. Final placements and resolved mates are recorded in assembly metadata.
- **STEP, QA, and mesh integrity**: STEP export now declares
  `SI_UNIT($,.METRE.)` while numeric coordinates remain metres; re-import QA
  uses metre cascade units. `manifest.json` now uses redacted parameters so an
  uploaded STEP base64 is not published in either `manifest.json` or
  `faces.json`. Gmsh now requires `metadata.qa.passed == true` and a valid
  template, and scales millimetre STEP import back to metres. Direct CAD/CAM
  rebuilds remove stale outputs before validation/build when the stem is safe.
  The contract requires explicit `cam` for `general-3d`, `step-import-3d`, and
  `assembly-3d` before CAD work starts.
- **Drawings**: sheet sizes now A0–A4 landscape. STEP length-unit parsing is
  fail-closed and geometry is imported to millimetres; the previous model-size
  span heuristic was removed. DXF now includes a paper-space layout named
  `Sheet` with page setup and full-sheet viewport plus six native linear
  dimensions (front/top/right width and height). PDF carries deterministic Info
  metadata. Failed rendering or failed configured DWG conversion removes all
  drawing outputs (SVG, DXF, PDF, DWG, and JSON). At that stage DWG required an
  operator-installed ODA or GNU LibreDWG converter via `AEROFORGE_DWG_CONVERTER`;
  no converter is bundled, and real converter round-trip is verified in the
  2026-12-24 update below.
- **Advanced CAM**: added `contour_5_axis` (linear 5-axis A/C contour path with
  a ball-end mill, 2–500 points, 5-axis machine/rotary limits, and containment
  bounds checks). `turning` gained optional `finish_allowance_mm`;
  `surface_3d` gained optional `direction` and `tool_type`. Turning G95 feed
  validation now checks `feed_mm_per_rev * spindle_rpm <= max_feed_mm_min`, and
  G-code validation tracks G94/G95 plus current spindle. G2/G3 arcs are checked
  for plane/prior position, I/J/K/R geometry, and conservative full-circle
  travel extents. Stale G-code/CAM plans are removed before failed rebuilds when
  the stem is safe. Single-tool fixed-template plans omit `T/M6` so no-ATC
  machines validate them; multi-tool plans still require
  `supports_tool_change`. Fixed-template machine-limit failures may still write
  a `passed: false` plan for audit, but the job fails closed and publishes no
  manifest. Contour_5_axis is linear interpolation, not kinematic singular or
  collision simulation.
- **Browser and client parity**: client validators mirror torus/hole,
  assembly mates, A0–A4 sheets, contour_5_axis, turning `finish_allowance_mm`,
  surface `direction`/`tool_type`, and the early explicit-CAM requirement for
  general templates. STEP file upload uses a generation token so stale file
  reads are ignored. Browser DXF import parses `$INSUNITS` and converts to
  millimetres (unitless=mm; inch/feet/mm/cm/m supported; unsupported values fail
  closed), and converts both `LWPOLYLINE` bulges and old-style
  `POLYLINE`/`VERTEX` bulges to `ARC` entities. OpenAPI was updated for A0–A4,
  mates, and the new feature types/processes.
- **Final review fixes (2026-12-23)**: `step-import-3d` validates the declared
  STEP length unit at contract time and imports with metre cascade units, so
  genuine millimetre, inch, and metre STEP files all become metres and draw at
  true size. All OpenCASCADE STEP unit reads/writes share one re-entrant
  `STEP_IO_LOCK` in `step_units.py`; QA import normalizes to metres even when
  called directly. `verify_step_artifact` owns metre import so direct callers
  match build-time QA. Gmsh face matching uses a curved-face bbox tolerance
  based on entity size while keeping center and area/length tight, so torus
  assemblies mesh. Drawing output cleanup runs before title/sheet validation.
  `contour_5_axis` defaults `safe_z_mm` to `max(5, max_path_z + 10)` on server
  and client, so negative-Z paths still retract to a positive height.
- **Verified locally on 2026-12-23**: full Python suite **309 tests OK
  (29 skipped)**, including the combined mated torus/hole assembly + A2 drawing
  + contour 5-axis end-to-end test and millimetre/metre STEP import-to-drawing
  test; full frontend suite **616 passed (4 skipped)**; `npm run typecheck`,
  `npm run lint`, production profile check, production build, production bundle
  check, and static headers check passed. Focused tests cover the new modelling,
  mate, drawing, STEP-unit, CAM, cleanup, client-parity, and browser DXF
  behaviours.
  Pending at that stage: real ODA/LibreDWG conversion and production PostgreSQL
  DSN/worker (both passed later; see the 2026-12-23 and 2026-12-24 updates),
  real Kubernetes cluster, deployed OIDC same-origin service, physical
  machining, and collision/kinematic machine simulation.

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
- OpenCADStudio and CADAM assets are now used under the owner's stated
  license agreement with their maintainers: CADAM's OpenSCAD WASM is vendored
  under `public/vendor/cadam/`, and an optional OpenCADStudio executable is
  supported for real DWG conversion without bundling its binary. See
  `docs/asset-provenance.md` for sources, hashes, notices, and limits.
- Fixed-template CAM is deterministic 2.5-D milling; the general CAM
  processes are a 2-axis turning profile (optional finish allowance), a 3-axis
  heightfield surface finish (optional direction/tool type), indexed 4-axis
  drilling, indexed 5-axis A/C drilling, and linear `contour_5_axis` A/C
  contouring. Contour_5_axis is linear interpolation, not kinematic singularity
  or collision simulation. Machine validation checks declared profile limits
  limits and conservative rapid-clearance, tool-reach, and configured
  simultaneous-rotary-rate checks; it is not collision simulation or machine
  certification.

## Deliberate boundaries

- General CAD uses an explicit, validated JSON feature language (including
  torus, hole, revolve, sweep, loft, shell, mirror, and linear/circular
  patterns), meter-declared STEP export/base64 import, and a multi-solid
  compound assembly with name, overall bounds, ordered feature_history, and
  resolved coincident, distance, and target-frame X/Y/Z angle mates. It is not
  arbitrary scripted CAD, an associative sketch-driven feature tree, a general
  arbitrary-geometry mate solver, or general B-rep editing. The browser UI has
  a structured feature-tree and assembly/mate editor with JSON as the source
  of truth plus STEP file upload; it is not a free-form browser B-rep modeler.
- Engineering drawings are generated from the job STEP for 3-D templates with
  projected views, border, A0–A4 sheet selection, custom title block (title,
  drawing number, revision, material, project, approved_by, notes), SVG, DXF
  R2018 with six native linear plus automatic circular diameter dimensions and
  a paper-space `Sheet` layout, PDF with metadata, and JSON. Drawings are
  generated for all templates including `wedge-2d`. STEP length units are
  parsed fail-closed.
  DWG is optional through an operator-installed external converter (ODA File
  Converter, GNU LibreDWG, or OpenCADStudio) selected by
  `AEROFORGE_DWG_CONVERTER`; no converter is bundled. OpenCADStudio and ODA
  DXF-to-DWG-to-DXF round trips are verified; real GNU LibreDWG R2000
  conversion is verified, with a readback limitation on rotated vertical
  dimensions. `scripts/setup-dwg-engines.sh` installs the optional ODA and
  LibreDWG tools. With no converter, no DWG is created and the manifest reports
  `dwg_supported: false`;
  `export_dwg` fails closed. A configured converter that is missing or fails
  also fails closed and removes all drawing outputs. Associative dimensions,
  partial-arc callouts, editable paper-space layouts, GD&T, and tolerance
  analysis are not implemented. See `docs/dwg-export.md`.
- STEP/DXF/STL, drawing SVG/PDF, and optionally drawing DWG, MSH, and G-code
  are supported for the implemented templates. IGES, BREP, OBJ, glTF,
  OpenFOAM, and VTK remain unsupported.
- Gmsh is GPLv2+ with a linking exception; commercial distribution of a
  closed-source image needs licence review. CadQuery/OpenCascade and other
  dependency licences still require the existing counsel review.
- No physics validation, certification, or production deployment claim is
  added by this CAD vertical.

## Update 2026-12-23 — independent browser CAD-CAM studio

- Added `src/lib/camStudio.ts` (`aeroforge.cam-studio.v1` and
  `aeroforge.cam-studio-plan.v1`): strict project validation; stock, tool,
  operation, and post model; deterministic facing, profile, pocket, and drill
  toolpath planning; `grbl`, `linuxcnc`, and `fanuc` G-code presets; Markdown
  setup sheet; and a coarse 2-D stock-removal coverage simulation.
- Added `src/components/cad/CadCamStudioPanel.tsx`, mounted inside the existing
  CAD Studio workspace. It edits stock, tools, operations, safe Z, work offset,
  and post; previews toolpaths in SVG; simulates coverage/playback; and offers
  local G-code, setup-sheet, and project JSON downloads plus project import.
  The latest CAD Studio sketch is loaded and kept in sync through the existing
  `aeroforge-cad-sketch-change` event and latest-sketch key.
- Added `docs/cadam-research-and-parity.md` with the CADAM research record,
  comparison matrix, independence statement, architecture, and honest limits.
  CADAM is a GPL-3.0 text-to-CAD/OpenSCAD WASM app with no CAM; this studio does
  not copy or depend on CADAM or OpenCADStudio.
- Guarded CAD Studio autosave until the saved-sketch load attempt finishes, so a
  page reload cannot overwrite the saved sketch with the empty initial
  document under React StrictMode double effects. Verified in the browser that
  reload restores the sketch and the CAM operations.
- Server template CAM (`cam_adapter.py`) remains separate and intact. The
  browser studio is a local 2.5-D starting planner, not a machine-validated
  post-processor, general 3-D kernel, or voxel collision simulator.

## Update 2026-12-23 — multi-agent production-hardening pass

Six parallel agents extended modelling, drawings, CAM validation, browser CAM,
backend hardening, and the CAD Job panel UI.

- **CAD modelling, assemblies, and STEP import**: `assembly-3d` now accepts an
  optional `angle` mate: `{type: "angle", component, target, axis: "x"|"y"|"z", angle_deg}`.
  The component orientation becomes the target resolved orientation composed
  with a rotation about the target-frame axis by `angle_deg` (`R_component =
  R_target * R_axis(angle)`); existing component rotation is overridden, and
  `component_point_m`, `target_point_m`, `offset_m`, and unknown fields are
  rejected. Mates resolve in listed order with cycle checks and record both
  `resolved_translation_m` and `resolved_rotation_deg`; component metadata and
  exported geometry use the resolved placement. Existing `coincident` and
  `distance` mates are unchanged. General and assembly jobs now emit ordered
  `feature_history` metadata (index, type, safe normalized summary, solid
  count, volume, bounds; assembly entries include component and nested
  features; STEP base64 remains redacted). Through holes now cut the full solid
  regardless of the requested axis position. STEP import rejects surface-only
  results and requires valid positive solids; Gmsh rejects a STEP/Gmsh solid
  count mismatch. `cad_adapter` validates assembly placement/mate metadata.
- **Drawings for all templates**: `wedge-2d` now accepts the optional `drawing`
  config and the runner publishes `drawing.svg`, `drawing.dxf`, `drawing.pdf`,
  and `drawing.json` for every template while keeping `wedge.dxf`. The optional
  title block now accepts validated `project`, `approved_by`, and `notes`
  fields (defaults `AEROFORGE`, `NOT APPROVED`, `NONE`) and renders the
  deterministic `DRAWING_DATE` row. Drawings automatically detect full circular
  STEP edges, project them onto face-on front/top/right views, deduplicate and
  group coincident circles, render diameter callouts in SVG/PDF, and emit
  native DXF diameter `DIMENSION` entities (`6X DIA 8.00` style) alongside the
  six native linear dimensions. DXF validation checks exact total and circular
  dimension counts; SVG/PDF validation requires the callout labels. Partial
  arcs, associative dimensions, GD&T, and tolerance analysis remain
  unsupported.
- **CAM validation and safety checks**: optional machine profile fields
  `min_clearance_mm` (default `1.0`), `max_tool_length_mm` (default `null`),
  and `max_rotary_speed_deg_min` (default `null`) are validated and included in
  the normalized machine profile. Plans now include `toolpath_checks` and
  fail-closed checks for rapid clearance (part top plus `min_clearance_mm`, and
  turning retract envelope), tool reach when `max_tool_length_mm` is set, and
  simultaneous 5-axis rotary rate when `max_rotary_speed_deg_min` is set
  (zero-length rotary segments fail). Fixed-template CAM also performs rapid
  clearance and tool-reach checks. G-code validation tracks active feed across
  lines and rejects cutting moves with no valid active feed, including G95
  spindle-dependent feeds. Indexed 4/5-axis plans retract Z before indexing
  A/C. Bounds matching allows a 0.001 mm kernel bounding-box pad so nominal
  toolpath bounds still match padded CAD metadata. These remain deterministic
  safety screens, not full collision simulation, machine certification, or
  physical validation.
- **Backend and API hardening**: the STEP length-unit parser now uses a
  quoted-string/comment-aware statement scanner, rejects duplicate entity IDs,
  and rejects unterminated strings/comments. Deterministic intent parsing
  rejects path/URI inputs and non-degree wedge angle units, fixes
  cross-pattern value conflicts, and accepts `120 by 80 by 6 mm`,
  `120 x 80 x 6 mm`, and `6x 8mm bolt holes` forms. The local HTTP harness
  enforces a 4 MiB request-body limit, guards oversized `Last-Event-ID`
  headers, and returns 409 for deleted/invalid artifact work directories.
- **Browser feature tree and CAM studio**: the CAD Job panel now renders a
  structured feature-tree editor for `general-3d` (add/edit/remove/reorder
  common features and modifiers, mm/deg labels, inline errors, JSON fallback)
  and an assembly component/mate editor, with JSON still the source of truth.
  The local CAM studio adds a declared machine-profile gate
  (`name`, `axes`, `travelXMm`, `travelYMm`, `travelZMm`, `maxFeedMmMin`,
  `maxSpindleRpm`, `supportsToolChange`, `clearanceMm`) that blocks exports on
  travel/feed/spindle/tool-change/clearance failures, ball and bull tool types
  for facing, operation reorder/duplicate, toolpath SVG, and dimension-free
  R12 DXF toolpath export. Projects without `machine` still parse with defaults.
  OpenAPI and client validation parity are updated by the coordinator pass.
- **Coordinator verification (2026-12-23)**: full Python integration suite
  **341 tests OK (29 skipped)** after adding the bounds-pad regression test;
  full frontend suite **621 passed, 4 skipped** across 48 files; `npx tsc
  --noEmit`, `npx eslint .`, production profile check, production build,
  production bundle check, and static headers check passed. The live demo
  browser check selected `general-3d`, `assembly-3d`, and `wedge-2d` and
  confirmed the structured feature tree, angle-mate axis control, drawing
  project/approved-by/notes fields, wedge drawing settings, machine clearance,
  tool-length, and rotary-rate defaults, with no console messages. The visible
  sample defaults for `general-3d` and `assembly-3d` were run through the real
  CAD builder and all five advanced CAM processes; all produced passed plans
  and passed rapid-clearance, tool-reach, and rotary-rate checks where
  applicable. Frontend sample geometry was aligned so shared surface, turning,
  indexed, and contour defaults fit both templates. Do not treat this pass as
  production certification. Pending at that stage: real ODA/LibreDWG conversion
  and production PostgreSQL DSN/worker (both passed later; see the 2026-12-23
  and 2026-12-24 updates), real Kubernetes cluster, deployed OIDC same-origin
  service, physical machining, full B-rep visual associative modelling,
  collision/kinematic machine simulation, and machine certification.

## Update 2026-12-23 — engine integration and end-to-end verification

- **Browser 3-D modelling with CADAM/OpenSCAD WASM**: vendored the unmodified
  CADAM OpenSCAD runtime under `public/vendor/cadam/` and added the local
  `CAD Studio — 3-D modelling` panel. Compilation runs in a short-lived Web
  Worker with source, output, triangle, and time limits and returns STL plus
  bounds. The production release stages the runtime under `vendor/cadam/` with
  SHA-256 checksums, and the CSP allows `'wasm-unsafe-eval'` for the same-origin
  runtime. A real production-bundle Chromium run built the block, bracket, and
  flange examples with no CSP or console errors; the live dev browser built the
  bracket (272 triangles) and showed the shaded preview.
- **Shaded STL preview with Solidcraft theme metadata**: replaced the wireframe
  preview with a deterministic Canvas-2D shaded viewer (per-face normals,
  two-sided lighting, orbit, zoom, reset, bounded sampling). It uses small
  MIT OR Apache-2.0 Solidcraft render-catalog excerpts; no Solidcraft brand or
  binary assets are included. Focused tests passed (16) and the bracket with a
  through hole was checked visually in the browser.
- **Real DWG conversion through OpenCADStudio**: added an optional
  `opencadstudio` converter backend with R2018 output and semantic
  DXF-to-DWG-to-DXF round-trip validation. With OpenCADStudio v2026.52, a real
  adapter drawing DXF (78,388 bytes) produced a 31,470-byte `AC1032` DWG and a
  readback DXF (150,514 bytes) preserving dimensions, text, entity counts,
  layers, and layouts; a hole-plate test preserved 7 dimensions and the
  `DIA 12.00` callout. The binary is not committed. ODA and LibreDWG real
  conversion is verified in the 2026-12-24 update below. Real conversion is
  wired in CI with pinned SHA-256 checks.
- **Touching assembly meshing fix**: the Gmsh matcher now accepts coincident
  faces only when equal metadata descriptors pair one-to-one with equal Gmsh
  entities; unmatched, extra, or mismatched faces still fail closed. The
  default touching-box `assembly-3d` sample now meshes, and a regression test
  covers it.
- **Durable production verification**: a disposable PostgreSQL 16.2 cluster ran
  migrations `001`–`004` and five gated suites (**38 tests OK, 0 failed, 0
  skipped**), including new durable `general-3d` and `assembly-3d` flows through
  the authenticated API, worker, real CAD runner, and artifact store. The
  reusable command is `scripts/run-production-pg-tests.sh`; see
  `docs/production-postgres-verification.md`.
- **Live browser flow**: Playwright drove the default `general-3d` feature tree
  and default `assembly-3d` assembly through the local API and Vite proxy.
  Both jobs succeeded with STEP QA, mesh, CAM, drawings, and hash-verified
  downloads; Geometry loaded both real STL viewers with no console, page, or
  network errors. The opt-in spec is `e2e/cad-job-structured.spec.ts`.
- **Final local checks (2026-12-23)**: full Python suite **347 tests OK (31
  skipped)** with the real OpenCADStudio test running; full frontend suite **645
  passed (4 skipped)** across 52 files; `npx tsc --noEmit`, `npx eslint .`, and
  `git diff --check` passed; production build, CSP headers, release staging,
  checksum verification, and bundle checks passed; production Playwright **2
  passed** including OpenSCAD under CSP; live structured-editor Playwright **1
  passed** for default `general-3d` and `assembly-3d`.
- **Asset record**: sources, hashes, notices, and the owner's stated permission
  from the CADAM and OpenCADStudio maintainers are in
  `docs/asset-provenance.md`. The root AeroForge `LICENSE` remains an owner
  choice. Still unverified: Kubernetes and cluster isolation, deployed OIDC
  and same-origin service, S3 object storage, physical machining, collision
  simulation, and machine certification.

## Update 2026-12-24 — real ODA and GNU LibreDWG verification

- **ODA File Converter 27.11**: real adapter drawing conversion produced a
  22,530-byte R2018 DWG (`AC1032`), and ODA readback matched dimensions (7),
  texts (30), entity counts, layers, and layouts with zero audit errors. The
  adapter now performs this readback comparison and fails closed on a mismatch.
- **GNU LibreDWG 0.15**: built from the pinned source release; `dxf2dwg --as r2000`
  produced a 30,576-byte R2000 DWG (`AC1015`). Readback preserved texts, entity
  counts, layers, layouts, and dimension block labels, but lost the rotation
  angle of three vertical linear dimensions. Full content parity is not
  claimed for LibreDWG.
- **Setup and tests**: `scripts/setup-dwg-engines.sh` downloads ODA and builds
  LibreDWG under a user-owned folder. Focused drawing and real-converter tests
  passed **28 tests in 8.479 s**, with 1 skipped (OpenCADStudio was not present
  in the fresh sandbox). See `docs/dwg-export.md` for commands, hashes, and
  limits.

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
