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
| 3D/B-rep modeling | CSG mesh through OpenSCAD WASM; no B-rep, NURBS, STEP, or constraints | Server CadQuery 2.5.2/OpenCASCADE templates: fixed `wedge-2d`, `mounting-bracket-3d`, `flange-3d`; `general-3d` JSON feature tree with torus, hole, extrude/revolve/sweep/loft/shell/mirror and linear/circular patterns; meter-declared STEP export and base64 `step-import-3d` with redacted manifest metadata; multi-solid `assembly-3d` with translation-only coincident/distance mates, resolved placement/bounds metadata; STEP re-import QA, STL, tagged Gmsh mesh requiring passed QA; 3-D job drawings (A0–A4 sheets, paper-space layout, custom title blocks, six native DXF dimensions, SVG/DXF/PDF) | Server template pipeline remains the B-rep/drawing path with an explicit feature language and compound assemblies (no angle/rotation mates, visual associative feature tree, or browser B-rep kernel) |
| Prompt-driven modeling | LLM writes OpenSCAD source; parameter sliders update locally; agent self-review renders views | Deterministic local drafting prompt parser and server template prompt parser; no LLM and no generated code | Studio stays deterministic/local; no LLM text-to-CAD claim yet |
| Stock definition | None | Server CAM derives stock from template parameters plus margin, with optional `cam` overrides | Editable stock origin, width, height, thickness in `cam-studio.v1` project |
| Tool library | None | Fixed profile end mill, diameter-matched drill, and advanced CAM process tools; optional stock/tool/feed/spindle overrides and declarative machine profile | Editable end-mill and drill tools with diameter, flutes, feed, plunge, and spindle fields; persisted in project (no ball-mill type) |
| Machining operations | None | Server 2.5-D outer profile, bracket/flange drilling, and center-bore pocket; advanced general-template `turning` (2-axis profile with optional finish allowance), `surface_3d` (3-axis heightfield raster finish with direction/tool type), `indexed_4_axis` (indexed drilling), `indexed_5_axis` (indexed A/C drilling), and `contour_5_axis` (linear A/C 5-axis contour path with ball-end mill); machine-limit validation on G-code including A/C rotary limits, G95 feed, and G2/G3 arc extents | Browser-local `facing`, `profile`, `pocket`, and `drill` operations with depth, stepdown, stepover, tool selection, tool-type checks, and stock-bound failures; closed-polyline pockets use inward offsets and bounded core clearing |
| Post-processors | None | Deterministic G-code per process with declarative machine-profile limit checks (not collision simulation or controller certification) | Selectable deterministic post settings (`grbl`, `linuxcnc`, `fanuc`) with unit, work-offset, safe-Z, tool-change, spindle, and footer output; GRBL multi-tool plans fail explicitly |
| Toolpath preview | None (mesh viewer only) | JSON/G-code artifacts downloadable; no interactive toolpath preview | SVG toolpath preview with stock bounds, operation colors, pass and hole display |
| Stock-removal simulation | None | None | Lightweight 2D coverage simulation and toolpath playback screen; reports removed area ratio, warnings, and out-of-stock/gouge sample count; stock overruns are plan errors |
| G-code export | None | `wedge.gcode`/`part.gcode`/`flange.gcode`/`model.gcode`/`imported.gcode`/`assembly.gcode` and `cam-plan.json` through job manifest; advanced plans include machine validation | Local `.gcode` download from the browser plus setup-sheet export; server template G-code remains hash-verified through jobs |
| Setup sheet | None | CAM summary in `cam-plan.json` and UI gate | Generated setup sheet: stock, tools, operations, estimates, warnings, disclaimer |
| Offline/local independence | Browser compile, but depends on project backend/Supabase and AI providers for generation | CAD Studio runs offline; server CAD jobs need connected same-origin service | Core browser sketch + CAM plan + preview + simulation + G-code run offline with no server or LLM |
| Import/export | STL/SCAD/DXF input/output, images, GLB/OBJ/FBX for mesh mode | Browser DXF/SVG/JSON with structurally valid R2000 native DIMENSION entities (round-trip tested); DXF import converts `$INSUNITS` to mm and LWPOLYLINE plus old-style POLYLINE/VERTEX bulges to arcs; server STEP upload validates and normalizes declared units to metres and exports STEP/DXF/STL/MSH/G-code/drawing SVG/DXF/PDF/JSON with A0–A4 sheets, paper-space layout, custom title blocks, six native DXF dimensions, and optional DWG through a configured licensed external converter (none bundled) | Studio project JSON import/export, G-code, setup sheet, path/SVG preview helpers; reuses sketch DXF/SVG/JSON |
| Persistence | Supabase conversations, messages, images, meshes, media storage | Browser localStorage for sketch/latest job; server job store | Browser localStorage for studio project plus project JSON export/import; no multi-user editing |
| Auth/jobs | Supabase auth, conversation sharing, provider-backed AI jobs | Local bearer harness and fail-closed OIDC production job API with manifest artifacts | Studio remains local; server paths keep existing OIDC/project membership and fail-closed job boundaries |
| Licenses and dependencies | GPL-3.0 app, bundled GPL OpenSCAD WASM, BSD/LGPL SCAD libraries | Original AeroForge code; CadQuery/Gmsh/SU2 pinned Python stack; no OpenCADStudio/CADAM runtime dependency | Original TypeScript/Python code; no new runtime dependency for the browser studio and no CADAM/OpenSCAD WASM code |

## 3. Independence and license statement

The new studio is original AeroForge code. It does not copy CADAM source, does
not bundle or load OpenSCAD WASM, does not call CADAM or OpenCADStudio at
runtime or build time, and adds no dependency on either project. The cloned
CADAM repository under `/tmp/cadam-research` is a research reference only and
stays outside the workspace. No CADAM code, assets, benchmarks, or vendored
OpenSCAD binaries are included. Future work must keep the same boundary: use
the reference for product comparison, not for copied implementation or runtime
bindings.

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
  tools: ToolDefinition[]; // id, name, type end_mill|drill,
                           // diameterMm, flutes, feedMmMin, plungeMmMin,
                           // spindleRpm
  operations: CamOperation[]; // id, name, enabled, type
                              // facing|profile|pocket|drill, toolId,
                              // targetEntityId|null, depthMm, stepdownMm,
                              // stepoverPercent, feed/plunge/spindle overrides
  postId: 'grbl' | 'linuxcnc' | 'fanuc';
  safeZMm: number;
  workOffset: string; // e.g. G54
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
  optional translation-only coincident/distance mates, resolved mates, overall
  bounds/solid count, and per-component placement/bounds metadata). It is not a
  visual associative feature tree, an angle/rotation mate modeler, arbitrary
  scripted CAD, or general B-rep editing. Browser CAD remains a 2.5-D sketch
  workspace.
- Drawings are generated for 3-D server jobs: hidden-line projected front, top,
  right, and isometric views on A0–A4 landscape sheets with border/title block
  settings, SVG, DXF R2018 with six native linear dimensions and a paper-space
  `Sheet` layout, PDF with Info metadata, and JSON. Unit scale is parsed
  fail-closed from the STEP declaration; the span heuristic was removed. DWG is
  optional through a configured licensed external converter (ODA File
  Converter or GNU LibreDWG); no converter is bundled, real conversion is
  unverified, and the job fails closed when a configured converter is missing or
  fails, removing all drawing outputs. Associative dimensions, editable
  paper-space layouts, GD&T, and 2-D drawing generation for the wedge are not
  implemented.
- Server CAM adds 2-axis turning (optional finish allowance), 3-axis heightfield
  surface finishing (optional direction/tool type), indexed 4-axis drilling,
  indexed 5-axis A/C drilling, and linear `contour_5_axis` A/C contour paths.
  There is no arbitrary B-rep surface strategy, kinematic singularity or
  collision simulation, adaptive/HSM roughing, turning simulation, tabs,
  lead-in/out, rest machining, fixture avoidance, or tool holder/shank collision
  simulation. Machine validation checks declared travel/rotary/feed/spindle/
  axis/tool-change limits only, including G95 turning feed and G2/G3 arc extents.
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
- Still not verified: real ODA/LibreDWG conversion, production PostgreSQL DSN
  and worker, real Kubernetes cluster, deployed OIDC/same-origin service, or
  physical machining.

### Next work packages

1. **Associative CAD and browser modeling:** visual associative feature tree,
   angle/rotation mates and broader constraint solving, editable sketch-to-solid
   workflow, and optional browser B-rep/STEP viewer. Translation-only
   coincident/distance mates now exist server-side.
2. **DWG and drawing depth:** deploy a licensed ODA File Converter (or
   GPL-compliant LibreDWG) on workers and validate a real DWG round-trip;
   associative dimensions, editable paper-space layouts, GD&T, and editable
   drawing sheets. Generated A0–A4 sheets with a `Sheet` paper-space layout and
   six native DXF dimensions now exist.
3. **CAM depth:** arbitrary B-rep surface machining strategies, kinematic and
   collision-aware simultaneous 5-axis motion, adaptive clearing, turning
   simulation, tabs, lead-in/lead-out, G2/G3 plan output, rest machining,
   fixture/holder collision, and material-aware feeds/speeds. A linear
   `contour_5_axis` path now exists; G2/G3 arc geometry is validated for
   external/rendered G-code.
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
  `npm run build:production`: passed. The production build contains the studio
  in the `cad-agent` section and no CADAM/OpenCADStudio runtime.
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
  ODA/LibreDWG binary (only fake converter CLIs were tested), and live browser
  interaction for the new advanced templates. These remain pending
  gates; do not treat this pass as production certification.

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
