# Initial independent CAM feature

**Date:** 2026-12-23
**Status:** Implemented in the `cad-parametric` job pipeline for `wedge-2d`,
`mounting-bracket-3d`, and `flange-3d` (2.5-D milling), plus advanced
`turning`, `surface_3d`, `indexed_4_axis`, `indexed_5_axis`, and
`contour_5_axis` processes for `general-3d`, `step-import-3d`, and
`assembly-3d`.

## Goal and scope

Add a small, deterministic CAM stage that is owned by AeroForge and does not
depend on OpenCADStudio or any external CAM service. The stage covers:

- 2.5-D toolpath planning for the three fixed templates.
- Advanced planning for the general templates: 2-axis turning, 3-axis
  heightfield surface finishing, indexed 4-axis drilling, indexed 5-axis
  drilling with A and C rotary indexing, and linear 5-axis A/C contouring with a
  ball-end mill. Contour interpolation is linear; it is not kinematic singularity
  or collision simulation.
- G-code export in millimetres with explicit tool changes, safe retracts, and
  feed moves.
- A machine-readable `cam-plan.json` report with checks, tools, operations, and
  the G-code hash, including declarative machine-limit validation when a
  machine profile is supplied/required.
- Publication of the G-code and CAM plan through the existing job manifest.
- A CAM gate summary in the CAD Job panel.

These are deterministic starting plans, not a full CAM package. Machine
validation checks declared travel, rotary, feed, spindle, axis, and
tool-change limits only; it is not collision simulation, machine
certification, dimensional inspection, or physical validation.

## Design

`integration/aeroforge_integration/cam_adapter.py` is pure Python and needs no
new dependency. It reads a validated `aeroforge.cad-request.v1` request plus
the CAD `faces.json` geometry metadata and fails closed when the template,
dimension, QA pass state, or expected bounds do not match.

### Coordinate system and units

- Input CAD parameters are in metres; G-code output is in millimetres.
- X and Y use the CAD axes.
- Z=0 is the stock top surface. Cutting depths are negative.
- The work XY datum is the part XY datum: the plate centre for the bracket and
  the template origin for the wedge.

### Stock and operations

| Template | Default stock thickness | Operations | Output |
| --- | --- | --- | --- |
| `wedge-2d` | Assumed 6 mm plate (the CAD request has no thickness field) | Outer profile with a 3 mm end mill, 3 mm maximum stepdown, through depth plus 0.5 mm | `wedge.gcode` |
| `mounting-bracket-3d` | Request `thickness_m` | Four drilled mounting holes with a diameter-matched drill, then outer profile with a 3 mm end mill | `part.gcode` |
| `flange-3d` | Request `thickness_m` | Bolt-hole pattern with a diameter-matched drill, concentric circular `pocket` rings for the center bore with the 3 mm end mill, then outer circular profile offset outward by the tool radius | `flange.gcode` |
| `general-3d`, `step-import-3d`, `assembly-3d` | Request `cam.machine` profile; process parameters in millimetres | One explicit advanced process: `turning` (2-axis lathe profile with roughing/finish and optional `finish_allowance_mm`), `surface_3d` (3-axis heightfield raster with bilinear sampling, optional `direction` and `tool_type`), `indexed_4_axis` (A-axis indexed drilling), `indexed_5_axis` (A/C indexed drilling), or `contour_5_axis` (linear 5-axis A/C contour path with ball-end mill). Indexed drilling and contour paths are checked for containment within CAD metadata bounds. | `model.gcode`, `imported.gcode`, or `assembly.gcode` |

- The profile tool centre path is offset outward by the tool radius.
- The flange center-bore pocket fails closed if the tool diameter is not
  smaller than the bore diameter. Its concentric rings step over by 50% of the
  tool diameter and stay inside the bore radius minus the tool radius.
- Profile, pocket, and hole depths add a 0.5 mm through allowance below the
  stock. Single-tool plans emit only an `(TOOL: T1)` comment and omit `T/M6`, so
  a machine with `supports_tool_change: false` can validate them. Multi-tool
  plans emit `T/M6` for tool changes and require `supports_tool_change: true`;
  no-ATC machines fail such plans closed.
- The stock footprint adds a margin around the part so the cutter stays inside
  the declared stock bounds. The margin is `max(5 mm, tool diameter + 2 mm)`.
- Profile defaults are a 3 mm end mill at 12,000 rpm, 300 mm/min cutting feed,
  and 100 mm/min plunge. Drill defaults remain 3,000 rpm and 80 mm/min.

### Optional per-job CAM settings

A CAD request may include a `cam` object. For fixed templates the milling
fields are optional; every field is validated fail-closed. For the general
templates `cam.process`, `cam.process_parameters`, and `cam.machine` are
required early by `validate_cad_request`, before CAD build starts, and milling
override fields are rejected. A `cam.machine` profile is also accepted on
fixed templates to validate their G-code.

```json
{
  "schema": "aeroforge.cad-request.v1",
  "template": "wedge-2d",
  "units": "m",
  "parameters": { "theta_deg": 10.0 },
  "cam": {
    "stock_thickness_mm": 10.0,
    "tool_diameter_mm": 4.0,
    "feed_mm_min": 400.0,
    "plunge_mm_min": 140.0,
    "spindle_rpm": 10000
  }
}
```

| Field | Unit | Range | Default | Applies to |
| --- | --- | --- | --- | --- |
| `stock_thickness_mm` | mm | 1.0–250.0 | 6 mm for wedge; bracket or flange `thickness_m` | Stock thickness. For the bracket or flange it must equal `thickness_m` converted to mm. |
| `tool_diameter_mm` | mm | 0.5–20.0 | 3.0 | Profile and flange center-bore pocket end mill diameter and tool radius offset. |
| `feed_mm_min` | mm/min | 10.0–5000.0 | 300.0 | Profile and pocket cutting feed. |
| `plunge_mm_min` | mm/min | 5.0–2000.0 | 100.0 | Profile and pocket plunge feed. |
| `spindle_rpm` | rpm | whole number, 1000–30000 | 12000 | Profile and pocket end mill spindle speed. |

The resolved settings and the original overrides are recorded in
`cam-plan.json` under `settings`. Fixed-template fields appear as optional
inputs in the CAD Job panel. General templates expose a `process` selector,
`process_parameters` JSON, and `machine` profile JSON. A machine profile has
`name`, `axes` (3–5), `max_travel_mm` (`x`, `y`, `z`), optional `max_a_deg`,
optional `max_c_deg`, `max_feed_mm_min`, `max_spindle_rpm`, and
`supports_tool_change`.

Advanced process parameters:

- `turning`: `profile` (`[{z_mm, diameter_mm}]`), `stock_diameter_mm`,
  `feed_mm_per_rev`, `spindle_rpm`, optional `depth_of_cut_mm`,
  optional `finish_allowance_mm` (0 to `stock_diameter_mm / 2`, default 0).
- `surface_3d`: `surface` (`x_mm`, `y_mm`, rectangular `z_mm` grid),
  `tool_diameter_mm`, `stepover_mm`, `spindle_rpm`, `feed_mm_min`, optional
  `safe_z_mm`, optional `direction` (`x` or `y`, default `x`), optional
  `tool_type` (`end_mill`, `ball_end_mill`, or `bull_end_mill`, default
  `end_mill`).
- `indexed_4_axis`: `holes` (`[{angle_deg, x_mm, y_mm, depth_mm}]`),
  `spindle_rpm`, `feed_mm_min`, `plunge_mm_min`, optional `safe_z_mm`.
- `indexed_5_axis`: `holes`
  (`[{a_deg, c_deg, x_mm, y_mm, depth_mm}]`), `spindle_rpm`,
  `feed_mm_min`, `plunge_mm_min`, optional `safe_z_mm`. `a_deg` is in
  [-180, 180], `c_deg` is in [0, 360], and `depth_mm` is positive. The machine
  profile must have `axes` equal to 5 and must declare both `max_a_deg` and
  `max_c_deg`. G-code sets A and C before each hole and retracts to safe Z.
- `contour_5_axis`: `path` (2–500 points, each `{x_mm, y_mm, z_mm, a_deg,
  c_deg}`), `tool_diameter_mm`, `spindle_rpm`, `feed_mm_min`, optional
  `safe_z_mm`. Consecutive identical poses fail closed. The machine profile must
  have `axes` equal to 5 and declare `max_a_deg` and `max_c_deg`; every path
  point must be inside the machine rotary limits and contained within CAD
  bounds. The tool is a ball-end mill and G-code interpolates X/Y/Z/A/C linearly.

### Published artifacts

The `cad-parametric` runner publishes one G-code artifact and `cam-plan.json`
for all templates:

- `wedge.gcode`, `part.gcode`, `flange.gcode`, `model.gcode`,
  `imported.gcode`, or `assembly.gcode` with media type `text/x-gcode`.
- `cam-plan.json` with schema `aeroforge.cam-plan.v1` and media type
  `application/json`.
- 3-D jobs also publish `drawing.svg`, `drawing.dxf` (native dimensions),
  `drawing.pdf`, and `drawing.json`. If a licensed external DWG converter is
  configured, `drawing.dwg` is published and `dwg_supported` is true; with no
  converter, no DWG is published (`dwg_supported: false`). See
  `docs/dwg-export.md`.

The manifest also records a `cam` summary with `passed`, the plan and G-code
names, operation count, tool count, and estimated cut length. The runner fails
the job and publishes no manifest if the CAM checks fail.

## Checks

`cam-plan.json` contains boolean checks:

- `geometry_matches_request` — the generated template geometry matches the CAD
  metadata bounds. Surface/turning geometry bounds must match; indexed drilling
  and `contour_5_axis` paths must stay inside the CAD bounds with depth limits.
  The request contract checks CAM setting types, ranges, whole-number spindle
  speed, early advanced-process/machine requirements, and bracket/flange
  stock-thickness consistency before the job runs.
- `all_coordinates_finite` — no non-finite coordinates in the plan.
- `toolpath_within_stock` — fixed-template tool edges stay inside the declared
  stock XY bounds and cutting depths stay in the declared through-cut range.
- `machine_validation` — when a machine profile is supplied, rendered G-code
  coordinates, feed, spindle, axes, A/C rotary limits, arc extents, tool changes,
  and finite values stay within the declared profile. Turning G95 feed checks use
  `feed_mm_per_rev * spindle_rpm <= max_feed_mm_min`. G-code validation tracks
  G94/G95 and current spindle, supports G2/G3 with I/J/K/R geometry checks, and
  requires `supports_tool_change` only for multi-tool `T/M6` plans. This is a
  limit check, not collision simulation, kinematic certification, or machine
  certification.
- `gcode_nonempty` — the G-code file is non-empty and has the expected start and
  end markers.

## Verification

- `integration/tests/test_cam_adapter.py`, `test_cam_general.py`, and
  `test_cam_advanced.py` cover fixed-template toolpaths, general surface/turning/
  indexed 4-axis/indexed 5-axis/contour 5-axis dispatch, machine-profile
  validation, A/C rotary limits, feed-per-revolution checks, G2/G3 arc extents,
  bounds, stale-output cleanup, determinism, and fail-closed checks.
  `integration/tests/test_cad_contract.py` covers the `cam` request object and
  rejects unknown or invalid values, including flange cross-rules and early
  advanced process requirements.
- Final review/hardening pass 2026-12-23: full Python suite **309 tests OK
  (29 skipped)**; full frontend suite **616 passed (4 skipped)**; typecheck,
  lint, production profile, production build, production bundle check, and
  static headers passed. `contour_5_axis` default `safe_z_mm` is
  `max(5, max_path_z + 10)` on server and client, so negative-Z paths keep a
  positive retract height.
- The CAD runner, local harness, advanced job tests, and PostgreSQL CAD tests
  require the artifacts and verify the manifest and downloaded hashes.
- The CAD Job panel loads and hash-verifies `cam-plan.json` and shows a CAM gate
  card with operation count, tool count, and cut length.

## Limitations

- Fixed-template CAM is 2.5-D milling. General CAM is limited to 2-axis
  turning profiles, 3-axis heightfield raster finishes, indexed 4-axis
  drilling, indexed 5-axis A/C drilling, and linear `contour_5_axis` A/C paths.
  There is no arbitrary B-rep surface strategy, kinematic singularity or
  collision simulation, adaptive clearing, rest machining, fixture modelling, or
  tool-holder/shank collision. The browser CAM remains 2.5-D G0/G1 only and
  pocket clears only rectangles and circles. When a fixed-template machine
  validation fails, a `passed: false` plan may still be written for audit, but
  the runner fails the job closed and publishes no manifest.
- Generated G-code is a starting plan. Verify tooling, work holding, feeds,
  speeds, and the target machine post-processor before machining.
- The wedge plan assumes a 6 mm plate because the CAD template has no thickness
  parameter.
- The browser static release still does not execute CAD/CAM jobs locally; the
  CAM files are produced by the connected same-origin job service and downloaded
  with manifest hash checks.
