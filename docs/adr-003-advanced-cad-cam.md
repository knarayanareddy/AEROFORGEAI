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
  Supports box, cylinder, sphere, cone, and extrude primitives; revolve
  (polygon `[radius_m, axial_m]` profile and `angle_deg` around local Z);
  sweep (3-D polyline `path_m` with a circle, rectangle, or polygon profile
  and `right`/`transformed` transition); loft (2–8 circle/rectangle/polygon
  sections at distinct `z_m` values, optional `ruled`); `mirror` across
  `xy`, `xz`, or `yz` with optional `keep_original`; `linear_pattern` along
  a normalized direction; `circular_pattern` around local X, Y, or Z with
  optional partial angle; optional translate/rotate on base features;
  fillet and chamfer; shell with inward `thickness_m` and optional
  `open_face` (`top` default, `bottom`, `front`, `back`, `left`, `right`, or
  `none`); boolean union/cut/intersect with an inline base tool; and
  translate/rotate transforms on the current solid. Rejects unknown
  fields/types, non-finite values, bad ranges, invalid/self-intersecting
  profiles, repeated sweep points, duplicate loft heights, non-intersecting
  cuts, and empty or zero-volume solids.
- `step-import-3d`: strict base64 STEP upload up to 2,000,000 decoded bytes
  with an ISO-10303-21 header check, imported through CadQuery. Does not accept
  external file paths. Records `STEP_IMPORTED` provenance and redacts base64
  from geometry metadata.
- `assembly-3d`: 2–12 uniquely named components built from the same feature
  language, optionally translated/rotated, combined into a multi-solid
  compound, with an optional assembly `name`. Records
  `CADQUERY_ASSEMBLY_GENERATED` and writes an `assembly` metadata object in
  `faces.json` with the assembly name, overall `bounds_m` and `solid_count`,
  and per-component `name`, `translation_m`, `rotation_deg`, `solid_count`,
  and `bounds_m`. This is placement metadata, not named mates or constraints.
- Stems: `model`, `imported`, `assembly`. STEP QA now checks expected solid
  count; faces are tagged `body`; tag-driven Gmsh meshing supports multi-volume
  compounds.

### Engineering drawings

- Every 3-D job generates `drawing.svg`, `drawing.dxf`, `drawing.pdf`, and
  `drawing.json` from its STEP using OpenCASCADE hidden-line projection.
- Views: front, top, right, and isometric on an A3 or A4 landscape sheet
  with border and title block. An optional request `drawing` object sets
  `title`, `drawing_number`, `revision`, `material`, and `sheet_size`
  (`A3`/`A4`); defaults remain `AEROFORGE <TEMPLATE>`, `AF-<TEMPLATE>`,
  revision `A`, material `NOT SPECIFIED`, and `A3`. Unknown or invalid fields
  fail closed. DXF is R2018 with layers `OUTLINE`, `HIDDEN`, `DIM`, `TITLE`,
  `BORDER` and native ezdxf `DIMENSION` entities. PDF is a deterministic vector
  sheet with no new dependency.
- DWG is optional and delegated to an operator-installed, licensed external
  converter selected through `AEROFORGE_DWG_CONVERTER`: ODA File Converter
  (proprietary; commercial use needs an ODA licence and the binary is not
  redistributable), GNU LibreDWG (GPLv3+; R2000 output, experimental), or the
  legacy custom command/callable contract. No converter is bundled.
- With no converter configured, the manifest records a `drawing` summary with
  `dwg_supported: false` and no `drawing.dwg` exists; `export_dwg` fails
  closed. When a converter is configured and succeeds, the runner publishes
  `drawing.dwg`, records `dwg_supported: true`, and includes `dwg` in the
  drawing formats. A missing, failing, or invalid converter fails the job
  closed. See `docs/dwg-export.md`. The 2-D wedge still exports a profile DXF,
  not a drawing sheet.

### Advanced CAM and machine validation

- `general-3d`, `step-import-3d`, and `assembly-3d` require `cam.process`
  (`turning`, `surface_3d`, `indexed_4_axis`, or `indexed_5_axis`),
  `cam.process_parameters`, and a `cam.machine` profile.
  - `turning`: 2-axis lathe profile with roughing and finish passes.
  - `surface_3d`: 3-axis heightfield raster finish with bilinear sampling.
  - `indexed_4_axis`: indexed 4-axis drilling.
  - `indexed_5_axis`: indexed 5-axis A/C drilling with `a_deg`/`c_deg` hole
    positions and safe-Z retracts (not simultaneous five-axis contouring).
- Fixed templates keep 2.5-D milling and can optionally validate their G-code
  against a machine profile.
- Machine profiles declare axes (3–5), travel, optional `max_a_deg` and
  `max_c_deg` rotary limits, feed, spindle, and tool-change support. Rendered
  G-code is checked against the declared limits, including A/C rotary words.
  `indexed_5_axis` requires exactly 5 axes and both rotary limits. Toolpath
  bounds are checked against CAD metadata bounds.
  Machine validation is not collision simulation, machine certification, or
  physical validation.

### Browser UI and audit fixes

- CAD Job panel exposes all six templates; JSON feature-tree/assembly input;
  STEP file upload or base64; drawing title-block and A3/A4 inputs; and
  advanced CAM process, process-parameters, and machine JSON inputs, including
  indexed 5-axis. Drawing artifacts appear in the generic manifest list.
- Geometry selects the actual STL artifact (`flange.stl`, `part.stl`,
  `model.stl`, `imported.stl`, `assembly.stl`) instead of hard-coding `part.stl`.
- Browser CAM checks tool type for each operation, honors profile target
  selection, fails plans that leave stock bounds or cut below stock, clears
  closed-polyline pockets with inward offset rings and a bounded core
  fallback, validates simple polygons fail-closed, and fails multi-tool GRBL
  plans because GRBL cannot automatically change tools.
- Browser DXF export/import was rewritten to emit structurally valid R2000
  DXF with native aligned `DIMENSION` entities, dimension blocks, tables,
  handles, and safer import validation. Imported dimensions round-trip.

## Independence and license boundary

CADAM and OpenCADStudio are GPL-3.0 projects. No code, assets, binaries, or
WASM from either project were copied into AeroForge. The new features are
original implementations using existing locked dependencies. Any future
bundling of OpenCADStudio (or another GPL component) requires a separate
license decision and notice review.

## Remaining gaps and production gates

The following are **not** implemented or not yet proven and must not be claimed
as complete:

- Associative feature trees, editable sketches driving solids, named assembly
  mates/constraints, and unrestricted B-rep editing. The general feature
  language supports revolve, sweep, loft, shell, mirror, and linear/circular
  patterns, but it is still not a visual associative modeler.
- Real ODA/LibreDWG conversion has not been run in this workspace because no
  converter binary is installed; only fake CLI emulation tests were run. Also
  missing: associative dimensions; paper-space/layout editing; GD&T; tolerance
  analysis; drawing generation for the 2-D wedge.
- Arbitrary B-rep surface machining strategies, simultaneous 5-axis
  contouring (indexed 5-axis A/C drilling is supported), adaptive clearing,
  rest machining, turning material-removal simulation, fixture and tool-holder
  collision simulation.
- Full controller-specific post-processors, backlash/acceleration modeling,
  and machine certification.
- Production readiness: full GitHub Actions CI, production PostgreSQL CAD tests
  (not run locally because the test DSN was unset), a real Kubernetes/worker
  cluster run, and deployed same-origin OIDC job-service verification.
- Full browser/UI verification of the new advanced templates in a deployed
  release and release approval of the static production bundle.

## Verification snapshot (2026-12-23)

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
