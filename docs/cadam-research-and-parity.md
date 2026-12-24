# CADAM research and independent CAD-CAM studio plan

**Date:** 2026-12-23
**Status:** Research and architecture record for the independent browser
CAD-CAM studio. This is a design record, not a certification or parity claim.

## 1. Executive correction: what CADAM actually is

CADAM (`https://github.com/Adam-CAD/CADAM`) is an open-source **text-to-CAD
web application** built on **OpenSCAD compiled to WebAssembly**, not a CAD-CAM
studio. It generates OpenSCAD source from prompts, extracts parameters as
sliders, renders previews, and exports mesh/CAD formats. It has **no CAM
engine**: there are no machining operations, tool libraries, stock definitions,
toolpath generators, machine/post-processor settings, material-removal
simulation, or G-code output.

Evidence from the repository and live-preview references:

- Repository and feature list: https://github.com/Adam-CAD/CADAM and
  https://github.com/Adam-CAD/CADAM/blob/master/README.md (local snapshot:
  `/tmp/cadam-research/README.md`). The README describes "AI-Powered
  Generation", "Parametric Controls", and exports as `.STL`, `.SCAD`, or
  `.DXF`.
- Package manifest: https://github.com/Adam-CAD/CADAM/blob/master/package.json
  (`/tmp/cadam-research/package.json`) uses React 19, TanStack Start, Three.js,
  Supabase, and AI provider SDKs. No CAM or G-code package/module is present.
- Vendored geometry runtime:
  https://github.com/Adam-CAD/CADAM/tree/master/src/vendor/openscad-wasm
  (`/tmp/cadam-research/src/vendor/openscad-wasm/openscad.js`,
  `openscad.wasm`, `SOURCE-OFFER.txt`) is the OpenSCAD WASM build.
- Benchmark corpus: https://github.com/Adam-CAD/CADAM/tree/master/benchmarks
  (`/tmp/cadam-research/benchmarks/README.md`) is a set of `.scad` examples and
  orbit GIFs, not a machining test suite.
- License: GPL-3.0 (`/tmp/cadam-research/LICENSE` and repository sidebar).
- Official page: https://www.adamcad.com/opensource frames it as an open
  workspace for prompts to 3D models and 3D-print/prototype exports.

The useful comparison is therefore split:

- **CAD parity target:** parametric prompt-driven modeling, parameter controls,
  preview, and local export.
- **CAM advantage:** CADAM has none, so AeroForge can be substantial and
  independent here without copying CADAM code or bundling OpenSCAD WASM.

## 2. Feature comparison

| Capability | CADAM | Current AeroForge | New independent CAD-CAM studio |
| --- | --- | --- | --- |
| CAD sketching | No sketch/constraint editor; OpenSCAD source is the model | Original browser 2D sketch editor: lines, polylines, rectangles, circles, arcs, text, dimensions, layers, snap, undo/redo, DXF/SVG/JSON | Reuses the browser 2D sketch document as the part profile input for CAM |
| 3D/B-rep modeling | CSG mesh through OpenSCAD WASM; no B-rep, NURBS, STEP, or constraints | Server CadQuery 2.5.2/OpenCASCADE templates: fixed `wedge-2d`, `mounting-bracket-3d`, `flange-3d`; `general-3d` JSON feature tree with torus, hole, extrude/revolve/sweep/loft/shell/mirror and linear/circular patterns; meter-declared STEP export and base64 `step-import-3d` with redacted manifest metadata; multi-solid `assembly-3d` with coincident/distance/angle mates, resolved placement/bounds metadata and ordered feature_history; STEP re-import QA, STL, tagged Gmsh mesh requiring passed QA; drawing sheets for all templates including wedge (A0–A4 sheets, paper-space layout, custom title blocks, six native linear plus automatic circular diameter DXF dimensions, SVG/DXF/PDF) | Server template pipeline remains the B-rep/drawing path with an explicit feature language and compound assemblies; the CAD Job panel has a structured feature-tree and assembly editor (not an associative sketch-driven or browser B-rep kernel) |
| Prompt-driven modeling | LLM writes OpenSCAD source; parameter sliders update locally; agent self-review renders views | Deterministic local drafting prompt parser and server template prompt parser; no LLM and no generated code | Studio stays deterministic/local; no LLM text-to-CAD claim yet |
| Stock definition | None | Server CAM derives stock from template parameters plus margin, with optional `cam` overrides | Editable stock origin, width, height, thickness in `cam-studio.v1` project |
| Tool library | None | Fixed profile end mill, diameter-matched drill, and advanced CAM process tools; optional stock/tool/feed/spindle overrides and declarative machine profile | Editable end-mill, drill, ball-end, and bull-end tools with diameter, corner radius, flutes, feed, plunge, and spindle fields; persisted in project |
| Machining operations | None | Server 2.5-D outer profile, bracket/flange drilling, and center-bore pocket; advanced general-template `turning` (2-axis profile with optional finish allowance), `surface_3d` (3-axis heightfield raster finish with direction/tool type), `indexed_4_axis` (indexed drilling), `indexed_5_axis` (indexed A/C drilling), and `contour_5_axis` (linear A/C 5-axis contour path with ball-end mill); machine-limit validation on G-code including A/C rotary limits, G95 feed, and G2/G3 arc extents | Browser-local `facing`, `profile`, `pocket`, and `drill` operations with depth, stepdown, stepover, tool selection, tool-type checks, and stock-bound failures; closed-polyline pockets use inward offsets and bounded core clearing; a declared machine-profile gate blocks exports on travel/feed/spindle/tool-change/clearance failures, and operations can be reordered or duplicated |
| Post-processors | None | Deterministic G-code per process with declarative machine-profile limit checks (not collision simulation or controller certification) | Selectable deterministic post settings (`grbl`, `linuxcnc`, `fanuc`) with unit, work-offset, safe-Z, tool-change, spindle, and footer output; GRBL multi-tool plans fail explicitly |
| Toolpath preview | None (mesh viewer only) | JSON/G-code artifacts downloadable; no interactive toolpath preview | SVG toolpath preview with stock bounds, operation colors, pass and hole display |
| Stock-removal simulation | None | None | Lightweight 2D coverage simulation and toolpath playback screen; reports removed area ratio, warnings, and out-of-stock/gouge sample count; stock overruns are plan errors |
| G-code export | None | `wedge.gcode`/`part.gcode`/`flange.gcode`/`model.gcode`/`imported.gcode`/`assembly.gcode` and `cam-plan.json` through job manifest; advanced plans include machine validation | Local `.gcode` download from the browser plus setup-sheet export; server template G-code remains hash-verified through jobs |
| Setup sheet | None | CAM summary in `cam-plan.json` and UI gate | Generated setup sheet: stock, tools, operations, estimates, warnings, disclaimer |
| Offline/local independence | Browser compile, but depends on project backend/Supabase and AI providers for generation | CAD Studio runs offline; server CAD jobs need connected same-origin service | Core browser sketch + CAM plan + preview + simulation + G-code run offline with no server or LLM |
| Import/export | STL/SCAD/DXF input/output, images, GLB/OBJ/FBX for mesh mode | Browser DXF/SVG/JSON with structurally valid R2000 native DIMENSION entities (round-trip tested); DXF import converts `$INSUNITS` to mm and LWPOLYLINE plus old-style POLYLINE/VERTEX bulges to arcs; server STEP upload validates and normalizes declared units to metres and exports STEP/DXF/STL/MSH/G-code/drawing SVG/DXF/PDF/JSON with A0–A4 sheets, paper-space layout, custom title blocks, six native linear plus automatic circular diameter DXF dimensions, and optional DWG through a configured external converter (none bundled) | Studio project JSON import/export, G-code, setup sheet, toolpath SVG, and dimension-free R12 DXF preview; reuses sketch DXF/SVG/JSON |
| Persistence | Supabase conversations, messages, images, meshes, media storage | Browser localStorage for sketch/latest job; server job store | Browser localStorage for studio project plus project JSON export/import; no multi-user editing |
| Auth/jobs | Supabase auth, conversation sharing, provider-backed AI jobs | Local bearer harness and fail-closed OIDC production job API with manifest artifacts | Studio remains local; server paths keep existing OIDC/project membership and fail-closed job boundaries |
| Licenses and dependencies | GPL-3.0 app, bundled GPL OpenSCAD WASM, BSD/LGPL SCAD libraries | Original AeroForge code; CadQuery/Gmsh/SU2 pinned Python stack; vendored CADAM/OpenSCAD WASM for browser 3-D modelling; optional OpenCADStudio DWG engine (not bundled) | Original TypeScript/Python CAM code; vendored CADAM/OpenSCAD WASM and Solidcraft render-catalog excerpts (see `docs/asset-provenance.md`) |

## 3. Asset and license record

The owner states that a license agreement has been reached with the CADAM and
OpenCADStudio maintainers and instructed that their assets and engines may be
used. The current tree vendors CADAM's unmodified OpenSCAD WASM for local
browser 3-D modelling, uses an optional OpenCADStudio executable for real DWG
conversion, and uses small MIT OR Apache-2.0 Solidcraft render-catalog excerpts
for STL preview themes. Details, hashes, notices, and limits are in
`docs/asset-provenance.md`. No OpenCADStudio binary or Solidcraft brand asset is
committed. The root AeroForge `LICENSE` for original code remains an owner
choice.

## 4. Architecture of the new studio

### Browser CAM engine: `src/lib/camStudio.ts`

A pure TypeScript, deterministic module with no network or model calls. It
owns:

- Project schema `aeroforge.cam-studio.v1` and strict validation/parsing.
- Stock/tool/operation/post data model and immutable helper updates.
- Geometry extraction from the existing `CadSketchDocument` closed shapes:
  rectangles, circles, and closed polylines.
- Deterministic 2.5-D toolpath planning:
  - `facing`: raster clearing over stock at a shallow depth.
  - `profile`: outer contour offset outward by tool radius with stepdown
    passes through the configured depth.
  - `pocket`: inward clearing for rectangular/circular targets with stepover.
  - `drill`: hole cycles for circle entities with depth passes.
- Post rendering: `renderCamGcode`, deterministic mm output with safe Z,
  tool changes, spindle control, feeds, and post-specific header/footer.
- Setup sheet rendering and project serialization/import.
- 2D stock-removal coverage simulation: grid cells marked removed along feed
  paths, removed ratio, warning list, and out-of-stock gouge sample count.

Toolpaths are deterministic for the same project and produce a plan object;
the UI never executes generated G-code or user-written code.

### Browser UI: `src/components/cad/CadCamStudioPanel.tsx`

A React panel that reuses the CAD Studio sketch document and renders:

- Stock and machine/post fields, safe Z, work offset.
- Editable tool list and operation list with add/enable/remove controls.
- Live plan errors/warnings and estimated cut length/time.
- SVG toolpath preview with stock outline and operation colors.
- Simulation toggle, playback progress, stats, and optional removed-cell view.
- G-code preview, setup-sheet preview, and local download buttons for G-code
  and project JSON.
- A small local host API (`window.aeroforgeCamStudio` when mounted) for
  automation: state, plan, G-code, export, and load.

The panel is mounted with the existing CAD Studio workspace so it works in the
demo and the fail-closed production `cad-studio-v2` profile. All browser
features are local and do not bypass the production job-service boundary.

### Server template CAM: `integration/aeroforge_integration/cam_adapter.py`

The existing server-side CAM path remains separate and intact:

- Consumes validated `aeroforge.cad-request.v1` plus `faces.json` geometry
  metadata.
- Generates deterministic wedge/bracket/flange profile, drilling, and
  circular pocket toolpaths, `wedge.gcode`/`part.gcode`/`flange.gcode`, and
  `cam-plan.json` (`aeroforge.cam-plan.v1`).
- Supports optional per-job `cam` overrides (`stock_thickness_mm`,
  `tool_diameter_mm`, `feed_mm_min`, `plunge_mm_min`, `spindle_rpm`).
- Fails closed on geometry mismatch, finite/bounds/stock checks, or empty
  G-code; the CAD runner publishes artifacts only through the validated job
  manifest and records a `cam` summary.

Browser CAM and server CAM do not share hidden state. The browser studio is
fully local for sketch-based 2.5-D work; the server path supplies B-rep
templates, STEP/mesh QA, and manifest-verified CAD job artifacts.

## 5. Key contract snapshots

### Project: `aeroforge.cam-studio.v1`

```ts
interface CamStudioProject {
  schema: 'aeroforge.cam-studio.v1';
  name: string;
  units: 'mm';
  sketch: CadSketchDocument; // existing aeroforge.cad-sketch.v1
  stock: { originXMm; originYMm; widthMm; heightMm; thicknessMm };
  tools: ToolDefinition[]; // id, name, type end_mill|drill|ball_end_mill|bull_end_mill,
                           // diameterMm, cornerRadiusMm (bull), flutes,
                           // feedMmMin, plungeMmMin, spindleRpm
  operations: CamOperation[]; // id, name, enabled, type
                              // facing|profile|pocket|drill, toolId,
                              // targetEntityId|null, depthMm, stepdownMm,
                              // stepoverPercent, feed/plunge/spindle overrides
  postId: 'grbl' | 'linuxcnc' | 'fanuc';
  safeZMm: number;
  workOffset: string; // e.g. G54
  machine?: { name; axes: 3|4|5; travelXMm; travelYMm; travelZMm;
              maxFeedMmMin; maxSpindleRpm; supportsToolChange; clearanceMm };
}
```

Validation fails closed on non-finite/out-of-range numbers, unknown fields,
missing tool references, duplicate IDs, and unsupported types. Enabled
operations with missing targets/tools produce plan errors rather than silent
G-code.

### Plan: `aeroforge.cam-studio-plan.v1`

```ts
interface CamStudioPlan {
  schema: 'aeroforge.cam-studio-plan.v1';
  passed: boolean;
  errors: string[];
  warnings: string[];
  operations: ToolpathOperation[]; // per-op passes (zMm + points, closed),
                                   // holes (x, y, depthMm), cut length, time,
                                   // warnings
  bounds: Bounds | null;
  estimatedCutLengthMm: number;
  estimatedTimeSec: number;
  machineValidation: { passed: boolean; checks; errors: string[] };
}
```

### Outputs

- G-code: `.nc` download with header, tool change, spindle on/off, cutting
  feeds, safe retracts, and an `M30` footer. `grbl`, `linuxcnc`, and `fanuc`
  presets differ in program markers, tool-change syntax, and line numbering.
  The UI shows a line/byte preview and never executes the file.
- Simulation: `StockSimulation` with grid dimensions, removed-cell mask,
  removed ratio, and a count of feed samples outside the stock bounds or
  below the stock bottom. It is a 2-D coverage screen, not a voxel cut model.
- Project JSON: `serializeCamStudioProject` / `parseCamStudioProject` for local
  save/load; Markdown setup sheet for shop handoff.
- Browser downloads use `aeroforge-cam.nc`, `aeroforge-setup.md`, and
  `aeroforge-project.json`. Server manifest artifacts remain `wedge.gcode` /
  `part.gcode` / `flange.gcode` + `cam-plan.json` with media type
  `text/x-gcode` / `application/json`.

## 6. Honest limits and next work packages

### Current limits

- Browser CAD is a 2.5-D sketch workspace, not a general 3D B-rep/NURBS
  kernel, constraint solver, or feature-tree modeler. It is not
  OpenSCAD-compatible and has no LLM source generation or self-review loop.
- Server geometry adds `general-3d` (validated JSON feature language with
  box/cylinder/sphere/cone/torus/extrude/revolve/sweep/loft, hole, mirror,
  linear/circular patterns, transforms, fillet/chamfer, shell, and boolean
  operations), meter-declared `step-import-3d` (base64 STEP upload, redacted in
  manifests), and `assembly-3d` (named multi-solid compound with assembly name,
  optional coincident/distance/angle mates, resolved mates, feature_history,
  overall bounds/solid count, and per-component placement/bounds metadata). The
  `angle` mate schema is `{type:"angle", component, target, axis:"x"|"y"|"z", angle_deg}`
  and composes the target orientation with a target-frame axis rotation;
  component rotation is overridden. It is not an associative sketch-driven
  feature tree, arbitrary-geometry constraint solver, arbitrary scripted CAD, or
  general B-rep editing. The browser CAD Job panel has a structured
  feature-tree and assembly editor over JSON; browser CAD Studio remains a
  2.5-D sketch workspace.
- Drawings are generated for every server CAD job including `wedge-2d`:
  hidden-line projected front, top, right, and isometric views on A0–A4
  landscape sheets with border/title block settings (`title`, `drawing_number`,
  `revision`, `material`, `project`, `approved_by`, `notes`, `sheet_size`),
  SVG, DXF R2018 with six native linear dimensions, automatic full-circle
  diameter callouts emitted as native DXF diameter dimensions, and a paper-space
  `Sheet` layout, PDF with Info metadata, and JSON. Unit scale is parsed
  fail-closed from the STEP declaration; the span heuristic was removed. DWG is
  optional through a configured external converter (ODA File Converter, GNU
  LibreDWG, or OpenCADStudio); no converter is bundled. OpenCADStudio and ODA
  DXF-to-DWG-to-DXF round trips are verified; real GNU LibreDWG R2000 conversion
  is verified, with a readback limitation on rotated vertical dimensions.
  `scripts/setup-dwg-engines.sh` installs the optional ODA and LibreDWG tools.
  The job fails closed when a configured converter is missing or fails, removing
  all drawing outputs. Partial-arc callouts, associative dimensions, editable
  paper-space layouts, GD&T, and tolerance analysis are not implemented.
- Server CAM adds 2-axis turning (optional finish allowance), 3-axis heightfield
  surface finishing (optional direction/tool type), indexed 4-axis drilling,
  indexed 5-axis A/C drilling, and linear `contour_5_axis` A/C contour paths.
  There is no arbitrary B-rep surface strategy, kinematic singularity or
  collision simulation, adaptive/HSM roughing, turning simulation, tabs,
  lead-in/out, rest machining, fixture avoidance, or tool holder/shank collision
  simulation. Machine validation checks declared travel/rotary/feed/spindle/axis/tool-change
  limits plus rapid clearance (`min_clearance_mm`), tool reach
  (`max_tool_length_mm`), and simultaneous rotary rate
  (`max_rotary_speed_deg_min`), including active-feed tracking and G95 turning
  feed. These are safety screens, not full collision simulation or machine
  certification.
- Simulation is a 2-D coverage screen for planning and teaching, not a
  full voxel/dexel material-removal or machine collision proof.
- Posts are small deterministic dialect presets, not certified controller
  post-processors. Backlash, acceleration, and controller-specific validation
  are not modeled.
- No live multi-user editing, comments, teams, billing, or cloud project
  storage. Existing OIDC/job boundaries still gate server jobs.
- No part metrology or manufacturing certification is claimed.

### Verification update 2026-12-23

- Hardening pass (latest, 2026-12-23): full Python suite **309 tests OK
  (29 skipped)**; full frontend suite **616 passed (4 skipped)**; typecheck,
  lint, production profile, production build, production bundle check, and
  static headers passed. Coverage added torus/hole, assembly coincident/distance mates and
  cycle rejection, A0–A2 sheets, paper-space layout and six native dimensions,
  PDF metadata, STEP unit export/import, drawing unit parsing, manifest base64
  redaction, Gmsh QA gating, early explicit CAM, contour_5_axis and containment,
  turning finish allowance, G95 feed checks, surface direction/tool_type, G2/G3
  arc extents, no-ATC single-tool plans, stale-output cleanup, client parity,
  STEP upload race, and browser DXF units/bulge handling.
- Earlier parallel hardening pass: full local Python suite **268 tests OK
  (29 skipped)**; full frontend suite **588 passed (4 skipped)**; typecheck,
  lint, production profile, production build, production bundle check, and
  static headers passed. New focused coverage: mirror/linear/circular pattern
  features, assembly bounds/solid-count metadata, drawing request config and A4
  output, indexed 5-axis A/C G-code and rotary-limit rejection, browser
  closed-polyline pocket clearing, and native DXF round-trip with ezdxf audit.
- Not verified at that stage: a real Kubernetes cluster, a deployed
  OIDC/same-origin service, or physical machining. The production PostgreSQL
  durable API/worker path was verified separately on 2026-12-23 (**38 tests
  OK**; see `docs/production-postgres-verification.md`), and ODA/LibreDWG
  conversion was verified on 2026-12-24 (below).

### Next work packages

1. **Associative CAD and browser modeling:** associative sketch-driven feature
   tree, broader arbitrary-geometry constraint solving (mates now include
   coincident, distance, and angle on target X/Y/Z axes), editable
   sketch-to-solid workflow, and optional browser B-rep/STEP viewer. A
   structured feature-tree and assembly editor now exists in the CAD Job panel.
2. **DWG and drawing depth:** use the configured ODA File Converter or
   LibreDWG backend on workers (real conversion verified on 2026-12-24); the
   remaining work is partial-arc callouts, associative dimensions, editable
   paper-space layouts, GD&T, and editable drawing sheets. Generated A0–A4
   sheets for all templates including wedge, with a `Sheet` paper-space layout,
   six native linear dimensions, and automatic circular diameter dimensions
   now exist.
3. **CAM depth:** arbitrary B-rep surface machining strategies, full kinematic
   and collision-aware simultaneous 5-axis motion, adaptive clearing, turning
   simulation, tabs, lead-in/lead-out, G2/G3 plan output, rest machining,
   fixture/holder collision, and material-aware feeds/speeds. A linear
   `contour_5_axis` path now exists; G2/G3 arc geometry, rapid clearance, tool
   reach, and simultaneous rotary-rate limits are checked as deterministic
   safety screens.
4. **Post framework:** declarative post editor, controller-specific validation,
   backlash/acceleration modeling, and backplot checks.
5. **Import/viewer parity:** named assembly structure metadata, STEP/BREP
   browser viewer, STL/OBJ/GLB preview improvements, and richer PDF setup
   sheets.
6. **Collaboration and integration:** project sharing, versioned projects,
   plugin/CLI/MCP surfaces, and optional LLM assistance with explicit review
   gates (never silent code execution).

## 7. Verification and source index

Checks run on 2026-12-23 in the workspace:

- `npx tsc --noEmit` and focused ESLint on the new library, new panel, panel
  test, and `CADStudioPanel.tsx`: passed.
- Focused Vitest run: 8 files, 71 tests passed (`camStudio`, new panel,
  `CADStudioPanel`, `CADJobPanel`, `cadJobRequest`, panel render, `cadSketch`,
  `cadStudioAgent`).
- `npm run check:production-profile`, `npm run check:production-bundle`, and
  `npm run build:production`: passed. The production build contains the browser
  studio and vendored CADAM/OpenSCAD WASM runtime in the `cad-agent` section;
  no OpenCADStudio binary is bundled.
- Live browser check on the demo dev server (cloud preview): loaded CAD Studio,
  added a 120 × 80 mm rectangle and a Ø8 mm circle through the CAD Studio host
  API, and saw the CAM panel sync to 2 entities and 2 closed targets. Added
  profile and drill operations; plan reported `PASSED · 2 ops · 1242.5 mm cut ·
  4 min 31 s`, 3 profile passes and 1 hole pass, and a 57-line G-code program.
  Downloaded `aeroforge-cam.nc` (930 bytes) through the real button. Turned on
  simulation: 11.1% removed coverage on a 40 × 28 cell grid, with 293
  out-of-stock/depth samples from the default through-depth of 6.5 mm in 6 mm
  stock; the panel labels these as samples, not a hard failure. Browser console
  showed no errors. A reload initially exposed a hydration race in CAD Studio:
  the empty initial sketch could overwrite the saved sketch. Autosave now waits
  for the saved-sketch load attempt; after the fix, a full page reload on the
  dev server restored 2 entities and 2 operations with `PASSED · 2 ops ·
  1242.5 mm cut · 4 min 31 s`. A screenshot check confirmed the panel layout,
  stock/tool fields, and green profile plus pink drill toolpath preview.

Not run in this pass: full repository test suite, real machine/controller
validation, a separate static production browser run, and physical cut tests.
Focused Python CAM tests from the earlier CAM work are unchanged by this pass.

Commands used for the focused frontend checks:

```bash
npx tsc --noEmit
npx eslint src/lib/camStudio.ts src/lib/camStudio.test.ts \
  src/components/cad/CadCamStudioPanel.tsx \
  src/components/cad/CadCamStudioPanel.test.tsx \
  src/components/cad/CADStudioPanel.tsx
npx vitest run src/lib/camStudio.test.ts \
  src/components/cad/CadCamStudioPanel.test.tsx \
  src/components/cad/CADStudioPanel.test.tsx \
  src/components/cad/CADJobPanel.test.tsx src/lib/cadJobRequest.test.ts \
  src/components/panels.render.test.tsx src/lib/cadSketch.test.ts \
  src/lib/cadStudioAgent.test.ts
npm run check:production-profile
npm run check:production-bundle
npm run build:production
```

### Update 2026-12-23 — advanced CAD, drawings, and CAM pass

Checks run after the advanced integration:

- Focused Python suites: **93 tests passed** across `test_cad_contract`,
  `test_cad_intent`, `test_cad_adapter`, `test_general_cad`,
  `test_cam_advanced`, `test_cam_adapter`, `test_cam_general`,
  `test_drawing_adapter`, `test_gmsh_adapter`, `test_cad_runner`,
  `test_local_cad_job`, and `test_advanced_jobs`. These cover real CadQuery
  feature-tree, STEP import, assembly, STEP QA, drawing SVG/DXF/PDF generation,
  tag-driven Gmsh meshing including multi-volume compounds, advanced CAM plans,
  machine validation, and manifest publication.
- Frontend: **86 tests passed** across `cadJobRequest`, `advancedCadCam`,
  `camStudio`, `cadSketch`, `CADJobPanel`, `CadCamStudioPanel`, and
  `panels.render`; `npx tsc --noEmit` and focused ESLint passed.
- Final review/hardening pass 2026-12-23: full Python suite **309 tests OK
  (29 skipped)**; full frontend suite **616 passed (4 skipped)**; typecheck,
  lint, production profile, production build, production bundle check, and
  static headers passed. Final fixes cover millimetre/metre STEP import
  normalization, a shared STEP unit lock, Gmsh curved-face bbox tolerance,
  drawing cleanup before validation, old-style POLYLINE bulge import, and a
  positive default contour 5-axis safe-Z floor. The seven documentation files
  were updated to match these verified facts.
- Not run in this pass: full GitHub Actions CI, production PostgreSQL CAD tests
  (DSN unset), real Kubernetes cluster execution, conversion with a real
  ODA/LibreDWG binary (only fake converter CLIs were tested at that stage;
  real ODA and LibreDWG conversion passed on 2026-12-24), and live browser
  interaction for the new advanced templates. These remain pending gates; do
  not treat this pass as production certification.

Source index:

- CADAM repository: https://github.com/Adam-CAD/CADAM
- CADAM README: https://github.com/Adam-CAD/CADAM/blob/master/README.md
- CADAM package: https://github.com/Adam-CAD/CADAM/blob/master/package.json
- CADAM license: https://github.com/Adam-CAD/CADAM/blob/master/LICENSE
- CADAM OpenSCAD WASM vendor directory:
  https://github.com/Adam-CAD/CADAM/tree/master/src/vendor/openscad-wasm
- CADAM benchmarks: https://github.com/Adam-CAD/CADAM/tree/master/benchmarks
- Local reference clone (research only): `/tmp/cadam-research`
- AeroForge CAD/CAM docs: `docs/cam-initial-feature.md`,
  `docs/cad-vertical-status.md`, `docs/adr-002-cad-studio-v2.md`
- AeroForge code: `src/lib/cadSketch.ts`, `src/lib/cadStudioAgent.ts`,
  `src/lib/camStudio.ts`, `src/components/cad/CadCamStudioPanel.tsx`,
  `integration/aeroforge_integration/cam_adapter.py`,
  `integration/aeroforge_integration/cad_runner.py`

### Update 2026-12-23 — parallel agent hardening pass

- Full Python integration suite: **340 tests OK (29 skipped)** after updating
  the mated-assembly drawing test for six linear plus three circular native DXF
  dimensions. New Python coverage includes assembly `angle` mates and real
  geometry rotation, ordered `feature_history`, through-hole positioning,
  surface-only STEP rejection, Gmsh solid-count mismatch, wedge drawing sheets,
  title-block `project`/`approved_by`/`notes`, circular diameter callouts,
  machine `min_clearance_mm`/`max_tool_length_mm`/`max_rotary_speed_deg_min`,
  rapid-clearance/tool-reach/simultaneous-rotary checks, active-feed G-code
  validation, indexed rotary retract ordering, STEP unit injection defenses,
  intent path/unit rejection, HTTP body/cursor limits, and deleted-workdir
  handling.
- Coordinator verification (2026-12-23): full Python suite **341 tests OK
  (29 skipped)**; full frontend suite **621 passed, 4 skipped**; typecheck,
  ESLint, production profile/build/bundle/static-header checks passed. The
  live demo browser check confirmed the structured feature-tree editor,
  assembly angle-mate axis control, drawing project/approved-by/notes fields,
  wedge drawing settings, and machine clearance/tool-length/rotary-rate sample
  fields with no console messages. All five advanced CAM processes passed on
  the visible `general-3d` and `assembly-3d` sample defaults after aligning the
  shared sample geometry and allowing a 0.001 mm CAD kernel bounding-box pad.
  Browser CAM studio changes were covered by Vitest and production build
  checks; a live job submission from the structured editors was not run.
- Remaining limits are unchanged where not explicitly superseded: no
  associative sketch-driven B-rep modeler, no partial-arc or GD&T drawing
  support, and no full collision/kinematic machine simulation or machine
  certification.

### Update 2026-12-23 — engine and asset integration

- **CADAM browser 3-D modelling:** vendored unmodified OpenSCAD WASM under
  `public/vendor/cadam/` and added the `CAD Studio — 3-D modelling` panel with
  block, bracket, and flange examples. A real production-bundle Chromium run
  under the CSP compiled the block (12 triangles, 40 × 30 × 10 mm), bracket
  (272 triangles, 60 × 32 × 8 mm), and flange (1,560 triangles, 90 × 90 × 8 mm);
  STL download and SCAD export worked; there were no CSP or console errors.
- **Solidcraft shaded preview:** replaced the faint wireframe STL viewer with a
  Canvas-2D shaded viewer (per-face normals, two-sided Lambert/Blinn-Phong,
  orbit, zoom, reset, bounded sampling) using small MIT OR Apache-2.0
  Solidcraft render-catalog excerpts as theme metadata. Focused tests passed
  (16); a live browser check showed the shaded bracket with a through hole.
- **OpenCADStudio real DWG engine:** added the optional `opencadstudio` backend.
  The installed v2026.52 AppImage converted the adapter DXF (78,388 bytes) to a
  31,470-byte R2018 DWG (`AC1032`) and read it back to a 150,514-byte DXF while
  preserving dimensions, text, entity counts, layers, and layouts. The binary
  is not committed; the workflow downloads and checks it in CI.
- **Production PostgreSQL verification:** a disposable PostgreSQL 16.2 cluster
  ran migrations `001`–`004` and all five gated suites: **38 tests OK, 0 failed,
  0 skipped**. New durable E2E tests cover `general-3d` and `assembly-3d`
  through authenticated API, worker, real CAD runner, and artifact store.
- **Touching assembly mesh fix:** Gmsh now pairs coincident faces one-to-one
  when the metadata and Gmsh duplicate counts match and their geometry is
  equal; it still rejects unmatched or extra faces. The default touching-box
  `assembly-3d` sample now meshes and completes with its default `surface_3d`
  CAM through the live browser flow.
- **Live structured-editor browser flow:** Playwright drove the default
  `general-3d` feature tree and default `assembly-3d` assembly through the
  real local API. Both jobs succeeded with STEP QA, mesh, CAM, drawings, and
  hash-verified downloads, and the Geometry panel loaded both real STL viewers
  with no console, page, or network errors.
- **Final local checks (2026-12-23):** full Python suite **347 tests OK, 31
  skipped** with the real OpenCADStudio test running; full frontend suite **645
  passed, 4 skipped** across 52 files; `npx tsc --noEmit`, `npx eslint .`, and
  `git diff --check` passed; production build, CSP headers, release staging,
  checksum verification, and bundle checks passed; production Playwright **2
  passed** including OpenSCAD compilation under CSP; live structured-editor
  Playwright **1 passed** for default `general-3d` and `assembly-3d`.
- **Still unverified:** a Kubernetes cluster, a deployed OIDC provider and
  same-origin proxy, S3-compatible object storage, physical machining, collision
  simulation, and machine certification. The root AeroForge `LICENSE` choice
  remains an owner decision.

### Update 2026-12-24 — real ODA and GNU LibreDWG verification

- **ODA File Converter 27.11** (AppImage SHA-256
  `1a6dfa8e944ff544957df73b752db32129721a98fc7897f272783634a47760ce`) converted
  the real hole-plate drawing DXF to a 22,530-byte R2018 DWG (`AC1032`), and
  the adapter readback matched dimensions (7), texts (30), entity counts,
  layers, and layouts with zero audit errors.
- **GNU LibreDWG 0.15** built from source converted the same drawing to a
  30,576-byte R2000 DWG (`AC1015`). Readback preserved texts, entity counts,
  layers, layouts, and dimension block labels, but lost the rotation angle of
  three vertical linear dimensions. Full content parity is not claimed.
- `scripts/setup-dwg-engines.sh` installs both optional tools and
  `docs/dwg-export.md` records commands, hashes, and limits. Focused tests
  passed **28 tests in 8.479 s**, with 1 skipped (OpenCADStudio was not present
  in the fresh sandbox).
