# ADR-003: Advanced CAD, drawings, and CAM foundation (`cad-parametric`)

**Status:** Implemented and locally verified; not production-certified
**Date:** 2026-12-23
**Scope:** `cad-parametric` job engine and CAD Job panel

## Decision

Extend the independent AeroForge CAD-CAM path with general 3-D input,
engineering drawing generation, and advanced CAM processes while keeping the
existing fail-closed contracts and artifact manifest. Continue to use original
AeroForge code and the already pinned CadQuery/OpenCASCADE, Gmsh, and ezdxf
libraries. Do not copy or bundle CADAM or OpenCADStudio source, binaries, or
OpenSCAD WASM.

The implementation is a foundation, not a one-stop certified CAD/CAM product.
The limits below are part of the decision.

## Implemented scope

### General 3-D CAD templates

- `general-3d`: validated JSON feature tree with 1–24 ordered features.
  Supports box, cylinder, sphere, cone, torus (`major_radius_m > minor_radius_m`),
  and extrude primitives; revolve (polygon `[radius_m, axial_m]` profile and
  `angle_deg` around local Z); sweep (3-D polyline `path_m` with a circle,
  rectangle, or polygon profile and `right`/`transformed` transition); loft
  (2–8 circle/rectangle/polygon sections at distinct `z_m` values, optional
  `ruled`); `hole` (`diameter_m`, `position_m`, `axis` x/y/z default z,
  `direction` positive/negative default negative, `depth_m` or `through=true`);
  `mirror` across `xy`, `xz`, or `yz` with optional `keep_original`;
  `linear_pattern` along a normalized direction; `circular_pattern` around
  local X, Y, or Z with optional partial angle; optional translate/rotate on
  base features; fillet and chamfer; shell with inward `thickness_m` and
  optional `open_face` (`top` default, `bottom`, `front`, `back`, `left`,
  `right`, or `none`); boolean union/cut/intersect with an inline base tool; and
  translate/rotate transforms on the current solid. Rejects unknown
  fields/types, non-finite values, bad ranges, invalid/self-intersecting
  profiles, repeated sweep points, duplicate loft heights, non-intersecting
  cuts/holes, and empty or zero-volume solids.
- `step-import-3d`: strict base64 STEP upload up to 2,000,000 decoded bytes
  with an ISO-10303-21 header check, imported through CadQuery. Does not accept
  external file paths. Records `STEP_IMPORTED` provenance and redacts base64
  from both `faces.json` and the published `manifest.json`.
- `assembly-3d`: 2–12 uniquely named components built from the same feature
  language, optionally translated/rotated, combined into a multi-solid
  compound, with an optional assembly `name` and optional `mates`. Mates are
  `coincident`, `distance`, or `angle` constraints between named components.
  Coincident/distance use `component_point_m`/`target_point_m`, with `axis`
  and `offset_m` for `distance`; angle uses `axis` (`x`, `y`, or `z`) and
  `angle_deg` and sets the component orientation to `R_target * R_axis(angle)`,
  overriding its configured rotation. Unknown references, self-mates, and
  dependency cycles fail closed. Resolution records both
  `resolved_translation_m` and `resolved_rotation_deg`. Records
  `CADQUERY_ASSEMBLY_GENERATED` and writes an `assembly` metadata object in
  `faces.json` with the assembly name, resolved mates, overall `bounds_m` and
  `solid_count`, and per-component final `name`, `translation_m`,
  `rotation_deg`, `solid_count`, and `bounds_m`.
- STEP export declares `SI_UNIT($,.METRE.)` while numeric coordinates remain
  metres; exact-fit re-import QA uses metre cascade units. Stems: `model`,
  `imported`, `assembly`. STEP QA checks expected solid count and finite
  metadata; faces are tagged `body`; tag-driven Gmsh meshing requires
  `metadata.qa.passed == true` and scales the millimetre STEP import back to
  metres for multi-volume compounds.

### Engineering drawings

- Every CAD job, including `wedge-2d`, generates `drawing.svg`, `drawing.dxf`,
  `drawing.pdf`, and `drawing.json` from its STEP using OpenCASCADE hidden-line
  projection.
- Views: front, top, right, and isometric on an A0–A4 landscape sheet with
  border and title block. An optional request `drawing` object sets `title`,
  `drawing_number`, `revision`, `material`, `project`, `approved_by`, `notes`,
  and `sheet_size` (`A0`–`A4`); defaults remain `AEROFORGE <TEMPLATE>`,
  `AF-<TEMPLATE>`, revision `A`, material `NOT SPECIFIED`, project
  `AEROFORGE`, approved by `NOT APPROVED`, notes `NONE`, and `A3`. Unknown or
  invalid fields fail closed. STEP length units are parsed from the file
  declaration and imported to millimetres fail-closed; the old model-size span
  heuristic was removed. DXF is R2018 with layers `OUTLINE`, `HIDDEN`, `DIM`,
  `TITLE`, `BORDER`, six native linear `DIMENSION` entities on the
  front/top/right views, native diameter `DIMENSION` entities for grouped
  full-circle callouts, and a paper-space `Sheet` layout with page setup and
  full-sheet viewport. PDF is a deterministic vector sheet with Info metadata
  and no new dependency. Failed rendering or failed configured DWG conversion
  removes all drawing outputs (SVG, DXF, PDF, DWG, and JSON).
- DWG is optional and delegated to an operator-installed external converter
  selected through `AEROFORGE_DWG_CONVERTER`: OpenCADStudio (GPL-3.0; owner
  states agreement; R2018 output with semantic round trip), ODA File Converter
  (proprietary; commercial use needs an ODA licence; R2018 output with semantic
  round trip; binary not redistributable), GNU LibreDWG (GPLv3+; R2000 output,
  experimental; verified conversion with a documented rotation-angle readback
  limitation), or the legacy custom command/callable contract. No converter is
  bundled. `scripts/setup-dwg-engines.sh` installs the optional ODA and
  LibreDWG tools under a user-owned folder.
- With no converter configured, the manifest records a `drawing` summary with
  `dwg_supported: false` and no `drawing.dwg` exists; `export_dwg` fails
  closed. When a converter is configured and succeeds, the runner publishes
  `drawing.dwg`, records `dwg_supported: true`, and includes `dwg` in the
  drawing formats. A missing, failing, or invalid converter fails the job
  closed. See `docs/dwg-export.md`. `wedge-2d` publishes both its profile
  `wedge.dxf` and the engineering drawing sheets.

### Advanced CAM and machine validation

- `general-3d`, `step-import-3d`, and `assembly-3d` require explicit
  `cam.process`, `cam.process_parameters`, and a `cam.machine` profile early in
  the request contract. Processes are `turning`, `surface_3d`, `indexed_4_axis`,
  `indexed_5_axis`, and `contour_5_axis`.
  - `turning`: 2-axis lathe profile with roughing and finish passes and optional
    `finish_allowance_mm`.
  - `surface_3d`: 3-axis heightfield raster finish with bilinear sampling,
    optional `direction` (`x`/`y`) and `tool_type` (`end_mill`,
    `ball_end_mill`, `bull_end_mill`).
  - `indexed_4_axis`: indexed 4-axis drilling.
  - `indexed_5_axis`: indexed 5-axis A/C drilling with `a_deg`/`c_deg` hole
    positions and safe-Z retracts.
  - `contour_5_axis`: simultaneous linear 5-axis A/C contour path (2–500 points)
    with a ball-end mill, 5-axis machine/rotary limits, and containment bounds
    checks; no kinematic singularity or collision simulation.
- Fixed templates keep 2.5-D milling and can optionally validate their G-code
  against a machine profile. Single-tool plans omit `T/M6` so no-ATC machines
  validate them; multi-tool plans still require `supports_tool_change`.
- Machine profiles declare axes (3–5), travel, optional `max_a_deg` and
  `max_c_deg` rotary limits, feed, spindle, tool-change support, and optional
  `min_clearance_mm` (default 1.0), `max_tool_length_mm`, and
  `max_rotary_speed_deg_min`. Rendered G-code is checked against the declared
  limits, including active feed, A/C rotary words, G95 turning feed
  (`feed_mm_per_rev * spindle_rpm <= max_feed_mm_min`), current spindle state,
  and G2/G3 arcs (`I/J/K/R`, plane/prior position, conservative full-circle
  travel extents). Plans also report `toolpath_checks` for rapid clearance,
  tool reach when a maximum tool length is declared, and simultaneous rotary
  rate when a maximum rotary speed is declared; fixed-template CAM also runs
  rapid-clearance and tool-reach checks. `indexed_5_axis` and `contour_5_axis`
  require exactly 5 axes and both rotary limits. Stale G-code/CAM plans are
  removed before failed rebuilds when the stem is safe. If fixed-template
  machine validation fails, a `passed: false` plan may be written for audit,
  but the job fails closed and publishes no manifest. Machine validation is not
  collision simulation, machine certification, or physical validation.

### Browser UI and audit fixes

- CAD Job panel exposes all six templates; a structured feature-tree and
  assembly/mate editor (including torus/hole, coincident/distance/angle mates)
  with JSON as the source of truth; STEP file upload or base64 with an upload
  generation token so stale file reads are ignored; drawing title-block
  (including project, approved_by, notes) and A0–A4 inputs; and advanced CAM
  process, process-parameters, and machine JSON inputs, including indexed
  5-axis, contour 5-axis, clearance, tool-length, and rotary-rate defaults.
  Client validators mirror torus/hole, assembly mates, A0–A4, contour_5_axis,
  turning `finish_allowance_mm`, surface `direction`/`tool_type`, and the early
  explicit-CAM requirement for general templates. Drawing artifacts appear in
  the generic manifest list.
- Geometry selects the actual STL artifact (`flange.stl`, `part.stl`,
  `model.stl`, `imported.stl`, `assembly.stl`) instead of hard-coding `part.stl`.
- Browser CAM checks tool type for each operation, honors profile target
  selection, fails plans that leave stock bounds or cut below stock, clears
  closed-polyline pockets with inward offset rings and a bounded core
  fallback, validates simple polygons fail-closed, and fails multi-tool GRBL
  plans because GRBL cannot automatically change tools.
- Browser DXF export/import was rewritten to emit structurally valid R2000
  DXF with native aligned `DIMENSION` entities, dimension blocks, tables,
  handles, and safer import validation. Imported dimensions round-trip. DXF
  import parses `$INSUNITS` and converts to millimetres (unitless=mm;
  inch/feet/mm/cm/m supported; unsupported values fail closed) and converts
  both `LWPOLYLINE` bulges and old-style `POLYLINE`/`VERTEX` bulges to `ARC`
  entities.

## Third-party integration and license boundary

The owner states that a license agreement has been reached with the CADAM and
OpenCADStudio maintainers and instructed that their assets and engines may be
used. The current tree vendors CADAM's unmodified OpenSCAD WASM under
`public/vendor/cadam/` for local browser 3-D modelling, supports an optional
OpenCADStudio executable for real DWG conversion, and uses small MIT OR
Apache-2.0 Solidcraft render-catalog excerpts for STL preview themes. The
OpenCADStudio binary is not committed and no Solidcraft brand asset is used.
Sources, hashes, notices, and limits are in `docs/asset-provenance.md`. The root
AeroForge `LICENSE` for original repository code remains an owner decision.

## Remaining gaps and production gates

The following are **not** implemented or not yet proven and must not be claimed
as complete:

- Associative feature trees, editable sketches driving solids, and
  unrestricted B-rep editing. Assembly mates now support `coincident`,
  `distance`, and `angle` (rotation about a target-frame X/Y/Z axis); the
  `angle` mate overrides the component's configured rotation and there is still
  no general arbitrary-geometry mate solver or rotation axis beyond the target
  X/Y/Z axes. The CAD Job panel has a structured feature-tree editor over the
  validated JSON program, but it is not an associative sketch-driven modeller
  or a browser B-rep kernel.
- Real OpenCADStudio, ODA File Converter, and GNU LibreDWG conversion is
  verified. OpenCADStudio and ODA round trips preserve dimensions, texts,
  entities, layers, and layouts. LibreDWG 0.15 R2000 output preserves entities,
  texts, layers, layouts, and dimension block labels on readback, but loses the
  rotation angle of vertical linear dimensions; full content parity is not
  claimed for LibreDWG. Also missing: associative dimensions; editable
  paper-space layouts (a generated `Sheet` layout with viewport now exists);
  GD&T; tolerance analysis; partial arc callouts. Drawing sheets now include
  `wedge-2d`; full-circle features get automatic grouped diameter callouts and
  native DXF diameter dimensions.
- Arbitrary B-rep surface machining strategies, full kinematic/collision
  simulation for five-axis machining, adaptive clearing, rest machining,
  turning material-removal simulation, fixture and tool-holder collision
  simulation. `contour_5_axis` provides linear A/C interpolation, not
  singularity-aware or collision-checked motion.
- Full controller-specific post-processors, backlash/acceleration modeling,
  and machine certification.
  - Production readiness: full GitHub Actions CI, a real Kubernetes/worker
  cluster run, and deployed same-origin OIDC job-service verification. Local
  production PostgreSQL CAD tests now pass against a disposable PostgreSQL
  16.2 cluster; see `docs/production-postgres-verification.md`.
- Full browser/UI verification of the new advanced templates in a deployed
  release and release approval of the static production bundle. Automated
  checks and a local demo live browser check of the new fields passed on
  2026-12-23; a deployed release and a live job submission from the new
  structured editors were not exercised in that check.

## Verification snapshot (2026-12-23)

- Final review fixes (2026-12-23): `step-import-3d` validates the declared STEP
  length unit at contract time and imports with metre cascade units, so
  millimetre, inch, and metre STEP files all become metres; a real millimetre
  and metre STEP import-to-drawing test checks bounds and 40 mm drawing width.
  One re-entrant `STEP_IO_LOCK` in `step_units.py` serializes all OpenCASCADE
  `write.step.unit`/`xstep.cascade.unit` changes across CAD export, QA,
  general STEP import, and drawing import; `verify_step_artifact` normalizes
  its own metre import when called directly. Gmsh descriptor matching allows a
  curved-face bbox tolerance based on entity size while keeping center and
  area/length tight, fixing torus mesh matching. Drawing output cleanup runs
  before title/sheet validation, so rejected requests remove stale outputs.
  Browser DXF import converts old-style `POLYLINE`/`VERTEX` bulges to arcs.
  `contour_5_axis` default `safe_z_mm` is `max(5, max_path_z + 10)` on server
  and client so negative-Z paths retract to a positive height. A combined
  end-to-end test covers a mated torus/hole assembly, A2 drawing, and contour
  5-axis CAM.
- Hardening pass (2026-12-23, latest): full Python suite **309 tests OK
  (29 skipped)**; full frontend suite **616 passed (4 skipped)**;
  `npm run typecheck`, `npm run lint`, production profile check, production
  build, production bundle check, and static headers passed. New coverage includes torus/hole features, assembly
  coincident/distance mates and cycle rejection, A0–A2 sheets, paper-space
  layout and six native dimensions, PDF metadata, STEP unit declaration and
  drawing-unit parsing, manifest base64 redaction, Gmsh QA gating, early CAM
  requirement, contour_5_axis and containment/limits, turning finish allowance
  and G95 feed checks, surface direction/tool_type, G2/G3 arc extents, no-ATC
  single-tool plans, stale-output cleanup, client parity, STEP upload race, and
  browser DXF `$INSUNITS`/bulge handling. Real DWG conversion, production
  PostgreSQL DSN/worker, real cluster execution, and deployed OIDC same-origin
  verification remain unverified. `OpenAPI` was updated for A0–A4, mates, new
  feature types/processes.
- Parallel hardening pass (2026-12-23): full Python suite **268 tests OK
  (29 skipped)** and full frontend suite **588 passed (4 skipped)**; typecheck,
  lint, production profile check, production build, production bundle check,
  and static headers passed. New coverage includes mirror/linear/circular
  patterns, assembly bounds and solid count, drawing request config with A4
  output, indexed 5-axis A/C G-code and rotary-limit rejection, closed-
  polyline browser pocket clearing, and native DXF dimension round-trip with
  an ezdxf audit. Real DWG conversion, production PostgreSQL DSN/worker, real
  cluster execution, and deployed OIDC same-origin verification remain
  unverified.
- 93 focused Python tests passed: contract, intent, CAD adapter, general CAD,
  CAM adapter/advanced/general, drawing adapter, Gmsh, runner, local job, and
  advanced job suites.
- 86 focused frontend tests passed: `cadJobRequest`, `advancedCadCam`,
  `camStudio`, `cadSketch`, `CADJobPanel`, `CadCamStudioPanel`, and
  `panels.render`.
- `npx tsc --noEmit` and focused ESLint passed.
- Production profile check, production bundle check, and
  `npm run build:production` passed.
- Live browser check on the local demo dev server (2026-12-23): selected
  `general-3d`, submitted the default feature-tree box with `surface_3d` CAM and
  a 3-axis machine profile, and got `succeeded`. The panel showed STEP QA
  passed (11/11), mesh passed (432 elements, minimum quality 0.436), CAM passed
  (1 operation, 1 tool, 844.2 mm cut length), and published `model.step`,
  `model.stl`, `drawing.svg`, `drawing.dxf`, `drawing.pdf`, `drawing.json`,
  `model.msh`, `model.gcode`, and `cam-plan.json` for the job.
- General CAD operations extension (2026-12-23): `test_general_cad`,
  `test_cad_contract`, and `test_advanced_jobs` passed with revolve, sweep,
  loft, and shell cases, assembly name/placement metadata assertions, and
  fail-closed validation checks.
- DWG wiring tests (2026-12-23): `test_drawing_adapter` and `test_cad_runner`
  passed with fake ODA and LibreDWG CLIs, covering exporter wiring, optional
  publication, stale-file cleanup, invalid output rejection, and fail-closed
  behaviour with no converter. No real ODA/LibreDWG binary was available to
  validate a real DWG round-trip.
- Production PostgreSQL CAD tests compiled but were not executed; no real
  cluster run, real-converter DWG conversion, or production certification is
  claimed.

## Verification snapshot — parallel agent hardening pass (2026-12-23)

- Full Python integration suite: **340 tests OK (29 skipped)**. This pass added
  tests for assembly `angle` mates and real geometry rotation, ordered
  `feature_history` metadata, through-hole positioning, surface-only STEP
  rejection, Gmsh solid-count mismatch, wedge drawing sheets, title-block
  `project`/`approved_by`/`notes`, circular diameter callouts and native DXF
  diameter dimensions, machine `min_clearance_mm`/`max_tool_length_mm`/
  `max_rotary_speed_deg_min`, rapid-clearance/tool-reach/simultaneous-rotary
  checks, missing active feed, indexed rotary retract ordering, STEP unit
  injection/duplicate IDs, intent path/unit rejection, HTTP body/cursor limits,
  deleted workdir handling, and browser CAM machine-gate/ball-bull/reorder/export
  behavior. The shared `test_advanced_jobs.py` expectation now checks 6 linear
  plus 3 circular native DXF dimensions (9 total) for the mated assembly.
- Coordinator verification (2026-12-23): full Python integration suite
  **341 tests OK (29 skipped)** after adding a bounds-pad regression test and
  aligning the shared frontend sample geometry. Full frontend suite **621
  passed, 4 skipped** across 48 files; `npx tsc --noEmit`, `npx eslint .`,
  production profile check, production build, production bundle check, and
  static headers check passed. The live demo browser check confirmed the
  structured feature tree, assembly angle-mate axis control, drawing
  project/approved-by/notes fields, wedge drawing settings, and machine
  clearance/tool-length/rotary-rate sample fields with no console messages.
  The visible `general-3d` and `assembly-3d` sample defaults were run through
  the real CAD builder and all five advanced CAM processes; every plan passed
  its machine and toolpath checks. Bounds matching now allows a 0.001 mm CAD
  kernel bounding-box pad. A live job submission from the new structured
  editors and a deployed release check were not run in this pass.
- Not verified: a real Kubernetes cluster, deployed OIDC same-origin service,
  physical machining, full collision/kinematic simulation, and machine
  certification. ODA File Converter and GNU LibreDWG real conversion passed on
  2026-12-24 (see `docs/dwg-export.md`); LibreDWG has the readback limitation
  described there. The local production PostgreSQL durable API/worker path
  passed **38 tests OK** on 2026-12-23 (see
  `docs/production-postgres-verification.md`). Angular mates are limited to
  X/Y/Z target-frame axes and override component rotation; partial-arc
  callouts, associative dimensions, GD&T, and tolerance analysis remain open.
