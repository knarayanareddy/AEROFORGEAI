# Initial independent CAM feature

**Date:** 2026-12-23
**Status:** Implemented in the `cad-parametric` job pipeline for `wedge-2d`,
`mounting-bracket-3d`, and `flange-3d` (2.5-D milling), plus advanced
`turning`, `surface_3d`, `indexed_4_axis`, and `indexed_5_axis` processes for
`general-3d`, `step-import-3d`, and `assembly-3d`.

## Goal and scope

Add a small, deterministic CAM stage that is owned by AeroForge and does not
depend on OpenCADStudio or any external CAM service. The stage covers:

- 2.5-D toolpath planning for the three fixed templates.
- Advanced planning for the general templates: 2-axis turning, 3-axis
  heightfield surface finishing, indexed 4-axis drilling, and indexed 5-axis
  drilling with A and C rotary indexing (not simultaneous five-axis contouring).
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
| `general-3d`, `step-import-3d`, `assembly-3d` | Request `cam.machine` profile; process parameters in millimetres | One explicit advanced process: `turning` (2-axis lathe profile with roughing/finish), `surface_3d` (3-axis heightfield raster with bilinear sampling), `indexed_4_axis` (A-axis indexed drilling), or `indexed_5_axis` (A/C indexed drilling). Toolpath bounds must match CAD metadata bounds. | `model.gcode`, `imported.gcode`, or `assembly.gcode` |

- The profile tool centre path is offset outward by the tool radius.
- The flange center-bore pocket fails closed if the tool diameter is not
  smaller than the bore diameter. Its concentric rings step over by 50% of the
  tool diameter and stay inside the bore radius minus the tool radius.
- Profile, pocket, and hole depths add a 0.5 mm through allowance below the
  stock. G-code emits a tool change only when the active tool changes.
- The stock footprint adds a margin around the part so the cutter stays inside
  the declared stock bounds. The margin is `max(5 mm, tool diameter + 2 mm)`.
- Profile defaults are a 3 mm end mill at 12,000 rpm, 300 mm/min cutting feed,
  and 100 mm/min plunge. Drill defaults remain 3,000 rpm and 80 mm/min.

### Optional per-job CAM settings

A CAD request may include a `cam` object. For fixed templates the milling
fields are optional; every field is validated fail-closed. For the general
templates `cam.process`, `cam.process_parameters`, and `cam.machine` are
required and milling override fields are rejected. A `cam.machine` profile is
also accepted on fixed templates to validate their G-code.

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
  `feed_mm_per_rev`, `spindle_rpm`, optional `depth_of_cut_mm`.
- `surface_3d`: `surface` (`x_mm`, `y_mm`, rectangular `z_mm` grid),
  `tool_diameter_mm`, `stepover_mm`, `spindle_rpm`, `feed_mm_min`, optional
  `safe_z_mm`.
- `indexed_4_axis`: `holes` (`[{angle_deg, x_mm, y_mm, depth_mm}]`),
  `spindle_rpm`, `feed_mm_min`, `plunge_mm_min`, optional `safe_z_mm`.
- `indexed_5_axis`: `holes`
  (`[{a_deg, c_deg, x_mm, y_mm, depth_mm}]`), `spindle_rpm`,
  `feed_mm_min`, `plunge_mm_min`, optional `safe_z_mm`. `a_deg` is in
  [-180, 180], `c_deg` is in [0, 360], and `depth_mm` is positive. The machine
  profile must have `axes` equal to 5 and must declare both `max_a_deg` and
  `max_c_deg`. G-code sets A and C before each hole and retracts to safe Z.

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
  metadata bounds (advanced plans require toolpath bounds to match CAD bounds).
  The request contract checks CAM setting types, ranges, whole-number spindle
  speed, advanced process requirements, machine profile fields, and
  bracket/flange stock-thickness consistency before the job runs.
- `all_coordinates_finite` — no non-finite coordinates in the plan.
- `toolpath_within_stock` — fixed-template tool edges stay inside the declared
  stock XY bounds and cutting depths stay in the declared through-cut range.
- `machine_validation` — when a machine profile is supplied, rendered G-code
  coordinates, feed, spindle, axes, A/C rotary limits, tool changes, and finite
  values stay within the declared profile. This is a limit check, not collision
  simulation or certification.
- `gcode_nonempty` — the G-code file is non-empty and has the expected start and
  end markers.

## Verification

- `integration/tests/test_cam_adapter.py`, `test_cam_general.py`, and
  `test_cam_advanced.py` cover fixed-template toolpaths, general surface/turning/
  indexed 4-axis and indexed 5-axis dispatch, machine-profile validation, A/C
  rotary limits, bounds, determinism, and fail-closed checks. `integration/tests/test_cad_contract.py` covers the
  `cam` request object and rejects unknown or invalid values, including flange
  cross-rules and advanced process requirements.
- The CAD runner, local harness, advanced job tests, and PostgreSQL CAD tests
  require the artifacts and verify the manifest and downloaded hashes.
- The CAD Job panel loads and hash-verifies `cam-plan.json` and shows a CAM gate
  card with operation count, tool count, and cut length.

## Limitations

- Fixed-template CAM is 2.5-D milling. General CAM is limited to 2-axis
  turning profiles, 3-axis heightfield raster finishes, indexed 4-axis
  drilling, and indexed 5-axis drilling with A and C indexing. No arbitrary
  B-rep surface strategies, simultaneous 5-axis contouring, adaptive clearing,
  rest machining, fixture modelling, or collision simulation. The browser CAM
  remains 2.5-D G0/G1 only and pocket clears only rectangles and circles.
- Generated G-code is a starting plan. Verify tooling, work holding, feeds,
  speeds, and the target machine post-processor before machining.
- The wedge plan assumes a 6 mm plate because the CAD template has no thickness
  parameter.
- The browser static release still does not execute CAD/CAM jobs locally; the
  CAM files are produced by the connected same-origin job service and downloaded
  with manifest hash checks.
