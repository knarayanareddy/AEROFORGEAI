# DWG export through a licensed external converter

**Date:** 2026-12-23
**Status:** Wired and locally verified with fake converter CLIs; no real ODA or
LibreDWG binary is installed in this workspace, so real DWG round-trip remains
a deployment check. No converter is bundled.

## Decision

AeroForge does not bundle a DWG writer. The generated drawing DXF (R2018) can
be converted to DWG by an operator-installed, licensed external converter.
Two real paths are supported:

1. **ODA File Converter (primary).** Proprietary freeware from the Open Design
   Alliance. Its command-line interface converts folders of DXF files to DWG.
   AeroForge requests `ACAD2018` / `DWG` output (header `AC1032`), with audit
   enabled and recursion disabled.
2. **GNU LibreDWG (alternative).** GPLv3+ external command (`dxf2dwg` or
   `dwgwrite`). AeroForge requests R2000 output (header `AC1015`) because the
   LibreDWG manual documents that version as the compatible output. LibreDWG
   describes `dxf2dwg` as experimental and notes that AutoCAD may reject some
   output; validate files in the target CAD application.

The previous generic contract is preserved: a callable receives
`(dxf_path, dwg_path)`, and any other executable path is invoked as
`converter dxf_path dwg_path` without a shell.

## Licence findings

| Converter | Licence | Deployment obligation |
| --- | --- | --- |
| ODA File Converter | Proprietary; ODA FAQ says the free download is for non-commercial use by non-members. Commercial use requires an ODA agreement. ODA does not distribute the converter and redistribution is restricted. | Install it on the worker host under the operator's own ODA terms. Do not copy it into the AeroForge repository, bundle, or OCI image unless the ODA licence explicitly allows it. |
| GNU LibreDWG | GPLv3 or later. | Use it as a separate executable. If it is distributed in a container or package, comply with GPL source and notice obligations. LibreDWG output is experimental and limited for older DWG versions. |

These are engineering notes, not legal advice. Confirm the licence with counsel
before commercial deployment.

## Configuration

Set `AEROFORGE_DWG_CONVERTER` for the worker process. The adapter reads the
variable on each call. No restart flag or new Python package is needed.

| Value | Behaviour |
| --- | --- |
| unset, empty, `off`, `none`, `0`, `false`, `disabled` | No converter. Drawings publish SVG, DXF, PDF, and JSON only. `drawing.dwg` is not created. `export_dwg()` raises `DrawingError`. |
| `oda` | Find `ODAFileConverter` on `PATH` and use the ODA keyword CLI. Missing executable fails closed with a clear error. |
| `/full/path/to/ODAFileConverter` (or the AppImage path) | Use that ODA executable. A basename containing `ODAFileConverter` selects the ODA backend. |
| `libredwg` | Find `dxf2dwg` or `dwgwrite` on `PATH` and request R2000 output. Missing executable fails closed. |
| `/full/path/to/dxf2dwg` or `/full/path/to/dwgwrite` | Use that LibreDWG executable. |
| `auto` | Find ODA first, then LibreDWG. If neither exists, behave as no converter (no DWG, `dwg_supported: false`). |
| any other executable path | Legacy `converter dxf_path dwg_path` contract. |

Linux headless workers need a display for the ODA GUI toolkit. If `DISPLAY` is
not set and `xvfb-run` is on `PATH`, AeroForge wraps the ODA command with
`xvfb-run -a`. Install `xvfb` for unattended ODA conversion.

Example:

```bash
# Install ODA File Converter from opendesign.com under your ODA terms.
# On headless Linux also install xvfb.
export AEROFORGE_DWG_CONVERTER=oda
# Or point to an AppImage / custom install:
# export AEROFORGE_DWG_CONVERTER=/opt/oda/ODAFileConverter.AppImage
```

## Drawing sheet and title block settings

Jobs that generate a drawing sheet for a 3-D template accept an optional
top-level `drawing` object in the CAD request:

```json
{
  "schema": "aeroforge.cad-request.v1",
  "template": "mounting-bracket-3d",
  "parameters": { "...": "..." },
  "drawing": {
    "title": "MOUNTING BRACKET",
    "drawing_number": "AF-BRACKET-001",
    "revision": "B",
    "material": "AL 6061-T6",
    "sheet_size": "A4"
  }
}
```

All fields are optional. When omitted, the runner uses `AEROFORGE <TEMPLATE>`,
`AF-<TEMPLATE>`, revision `A`, material `NOT SPECIFIED`, and sheet size `A3`.
`sheet_size` accepts `A0`, `A1`, `A2`, `A3`, or `A4` in landscape orientation.
The title block and SVG/PDF/DXF sheet layout use the same dimensions and contain
the title, drawing number, revision, material, sheet size, scale, sheet count,
projection, and units. The drawing adapter parses the STEP length-unit
declaration fail-closed and imports geometry to millimetres; it does not guess
units from model size. DXF includes a paper-space layout named `Sheet` with the
sheet page setup and a full-sheet viewport, plus six native linear dimensions
on the front/top/right views. PDF includes deterministic title/revision/material
Info metadata. Validation rejects unknown fields, non-string values, blank or
padded text, control characters, out-of-range lengths, and unsupported sheet
sizes. The resolved title block and sheet size are recorded in `drawing.json`
and in `manifest.drawing`.

## Wiring and fail-closed behaviour

- `generate_drawings()` calls `export_dwg()` when a converter is configured.
  On success, `drawing.dwg` is added to the drawing folder, `drawing.json`
  gains an `exports.dwg` hash record, and `capabilities.dwg` reports
  `supported: true`, the converter kind, and the DWG version.
- With no converter configured, `generate_drawings()` still succeeds and
  reports `capabilities.dwg.supported: false` with a reason. The job does not
  invent or publish a DWG file.
- If a converter is explicitly configured (`oda`, `libredwg`, or a path) but
  is missing, or if conversion fails or emits an invalid DWG, the operation
  fails closed. `export_dwg()` raises `DrawingError`, removes any partial or
  stale `drawing.dwg`, and drawing generation fails closed in the same cleanup
  block: `drawing.svg`, `drawing.dxf`, `drawing.pdf`, `drawing.dwg`, and
  `drawing.json` are all removed and no manifest is published.
- The runner removes stale `drawing.dwg` before each build, publishes it only
  when present, and records `dwg_supported: true`, `formats` including
  `dwg`, and `dwg: "drawing.dwg"` in the manifest drawing summary.
- ODA on Linux can exit with a non-zero status even when it wrote a valid DWG.
  AeroForge therefore checks the output file after ODA runs: it must exist, be
  at least 64 bytes, have a valid `AC10xx` header, and match the requested
  version (`AC1032` for ODA R2018 or `AC1015` for LibreDWG R2000). If no valid
  output exists, the error includes the exit status and stderr/stdout detail.
- Inputs are staged in a temporary directory. The ODA command is fixed and uses
  no shell. The converter has a timeout (120 s for ODA/LibreDWG, 60 s for a
  legacy custom command). Output symlinks are rejected.

## Limits

- Output validation checks the DWG header and size, not a full DWG semantic
  audit. ODA audit mode is enabled; LibreDWG output should be opened in the
  target CAD application.
- Only R2018 (ODA) and R2000 (LibreDWG) output versions are requested. Other
  DWG versions are not exposed.
- The browser 2-D CAD Studio still exports DXF/SVG/JSON locally. It does not
  produce DWG.

## Verification

On 2026-12-23, 100 focused Python tests passed across the CAD, CAM, drawing,
runner, API, and advanced job suites. This includes 11 drawing adapter tests and
9 runner tests that use fake ODA File Converter and LibreDWG CLIs to check
command arguments, R2018/R2000 header validation, ODA non-zero-exit handling,
legacy custom command compatibility, optional runner publication, stale DWG
cleanup, and fail-closed errors with no converter or a broken converter. No real
ODA or LibreDWG binary was available, so a real DWG round-trip is still a
worker deployment check.

### Hardening update 2026-12-23

The full Python suite passed **309 tests OK (29 skipped)**. Drawing tests cover
A0–A2 sheets in addition to A3/A4, the paper-space `Sheet` layout, six native
linear dimensions, deterministic PDF metadata, STEP unit parsing fail-closed at
unit boundaries, millimetre and metre STEP import-to-drawing scaling, stale
output removal before field validation, and removal of every drawing output
when rendering or a configured DWG conversion fails. Real ODA/LibreDWG
conversion remains unverified because no converter binary is installed.
