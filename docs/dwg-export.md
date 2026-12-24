# DWG export through a configured external converter

**Date:** 2026-12-24
**Status:** Real DXF to DWG conversion and semantic round trip verified with
OpenCADStudio 2026.52 and ODA File Converter 27.11. Real R2000 conversion is
verified with GNU LibreDWG 0.15; its readback loses the rotation angle of
vertical linear dimensions, so full content parity is not claimed for
LibreDWG. No converter binary is bundled. Every CAD template, including
`wedge-2d`, publishes an engineering drawing sheet. Circular STEP features
produce native DXF diameter dimensions and SVG/PDF callouts.

## Decision

AeroForge does not bundle a DWG writer. The generated drawing DXF (R2018) can
be converted to DWG by an operator-installed external converter. Three real
paths are supported and were verified locally on 2026-12-24:

1. **OpenCADStudio (verified real path).** The native headless CLI converts DXF
   to DWG with `--export IN OUT --target-version 2018` and writes R2018 output
   (header `AC1032`). OpenCADStudio can also read the DWG back to DXF, so the
   adapter compares the round-trip dimensions, texts, entity counts, layers, and
   layouts with the source DXF. Any mismatch fails closed.
2. **ODA File Converter (verified real path).** Proprietary freeware from the
   Open Design Alliance. Its command-line interface converts folders of DXF
   files to DWG. AeroForge requests `ACAD2018` / `DWG` output (header `AC1032`),
   with audit enabled and recursion disabled. The adapter reads the DWG back to
   DXF with the same converter and compares dimensions, texts, entity counts,
   layers, and layouts with the source; any mismatch fails closed.
3. **GNU LibreDWG (verified real conversion, experimental).** GPLv3+ external
   command (`dxf2dwg` or `dwgwrite`). AeroForge requests R2000 output (header
   `AC1015`) because the LibreDWG manual documents that version as the compatible
   output. LibreDWG 0.15 readback preserves entities, texts, layers, layouts,
   and dimension block labels, but loses the rotation angle of vertical rotated
   linear dimensions. Their `get_measurement()` value becomes 0 after readback
   even though the displayed block label stays intact. LibreDWG calls
   `dxf2dwg` experimental and notes that AutoCAD may reject some output;
   validate files in the target CAD application.

The previous generic contract is preserved: a callable receives
`(dxf_path, dwg_path)`, and any other executable path is invoked as
`converter dxf_path dwg_path` without a shell.

## Licence findings

| Converter | Licence | Deployment obligation |
| --- | --- | --- |
| OpenCADStudio | GPL-3.0. The project owner states that a licence agreement with the OpenCADStudio maintainers permits use of its assets and engine. | Use the external executable and keep GPL-3.0 source, licence, and notice attribution when distributing it or a combined work. Do not copy or bundle the binary into this repository. |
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
| `opencadstudio` | Find `OpenCADStudio` or `OpenCADStudio.AppImage` on `PATH` and use the native CLI with `--target-version 2018`. Missing executable fails closed. |
| `/full/path/to/OpenCADStudio.AppImage` (or an extracted `AppRun`) | Use that OpenCADStudio executable. A basename or resolved target name containing `OpenCADStudio` selects this backend. |
| `oda` | Find `ODAFileConverter` on `PATH` and use the ODA keyword CLI. Missing executable fails closed with a clear error. |
| `/full/path/to/ODAFileConverter` (or the AppImage path) | Use that ODA executable. A basename containing `ODAFileConverter` selects the ODA backend. |
| `libredwg` | Find `dxf2dwg` or `dwgwrite` on `PATH` and request R2000 output. Missing executable fails closed. |
| `/full/path/to/dxf2dwg` or `/full/path/to/dwgwrite` | Use that LibreDWG executable. |
| `auto` | Find ODA first, then OpenCADStudio, then LibreDWG. If none exists, behave as no converter (no DWG, `dwg_supported: false`). |
| any other executable path | Legacy `converter dxf_path dwg_path` contract. |

Linux headless workers need a display for the ODA GUI toolkit. If `DISPLAY` is
not set and `xvfb-run` is on `PATH`, AeroForge wraps the ODA command with
`xvfb-run -a` for both DXF-to-DWG and DWG-to-DXF validation. Install `xvfb` and
the Qt runtime libraries for unattended ODA conversion. AppImages need no FUSE
because AeroForge sets `APPIMAGE_EXTRACT_AND_RUN=1` for every `.AppImage` path,
including ODA.

### Install the optional engines locally

Run the helper script on Linux x86-64. It installs under a user-owned folder and
does not need root:

```bash
scripts/setup-dwg-engines.sh
# Optional subsets:
# scripts/setup-dwg-engines.sh --oda-only
# scripts/setup-dwg-engines.sh --libredwg-only
source "${AEROFORGE_DWG_TOOLS_DIR:-$HOME/.local/share/aeroforge/dwg-engines}/env.sh"
```

The script downloads the pinned ODA File Converter 27.11 AppImage and verifies
its SHA-256 (`1a6dfa8e944ff544957df73b752db32129721a98fc7897f272783634a47760ce`),
then downloads GNU LibreDWG 0.15 source, verifies its SHA-256
(`916801cc25e5a549ce3d64819c5e37d50e326169294783284d4b03a354cf5bee`), builds it,
and installs only `dxf2dwg` and `dwg2dxf` under `libredwg/bin`. Set
`AEROFORGE_BUILD_JOBS=1` on a low-memory machine. The script prints an apt
command if `xvfb-run` is missing. On Ubuntu 24.04 the tested packages were:

```bash
sudo apt-get install -y xvfb libgl1 libglx-mesa0 libgl1-mesa-dri \
  libegl1 libopengl0 libx11-xcb1 libxcb-cursor0
```

When ODA is installed, the generated `env.sh` sets `AEROFORGE_DWG_CONVERTER`
to ODA and sets the `AEROFORGE_TEST_*` variables for real converter tests.
After `--libredwg-only`, `env.sh` sets `AEROFORGE_TEST_LIBREDWG` and the
LibreDWG `PATH` entry. To use LibreDWG for drawing export instead, override it:

```bash
export AEROFORGE_DWG_CONVERTER="$HOME/.local/share/aeroforge/dwg-engines/libredwg/bin/dxf2dwg"
```

ODA's download URL serves the current release; the pinned checksum fixes it to
27.11. If ODA publishes a new AppImage, update `ODA_URL` and `ODA_SHA256` in
the script after checking the new file.

Example:

```bash
# Install OpenCADStudio under the agreed licence terms and put the binary on
# PATH, or give its full path. The AppImage needs no FUSE because AeroForge sets
# APPIMAGE_EXTRACT_AND_RUN=1 for .AppImage files.
export AEROFORGE_DWG_CONVERTER=opencadstudio
# Or use an explicit AppImage or extracted AppRun path:
# export AEROFORGE_DWG_CONVERTER=/opt/OpenCADStudio/OpenCADStudio.AppImage

# ODA alternative. On headless Linux also install xvfb.
# export AEROFORGE_DWG_CONVERTER=oda

# LibreDWG alternative (experimental; validated for R2000 output).
# export AEROFORGE_DWG_CONVERTER=libredwg
```

## Drawing sheet and title block settings

Every CAD template, including `wedge-2d`, accepts an optional top-level
`drawing` object in the CAD request:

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
    "project": "AEROFORGE PROPULSION",
    "approved_by": "J DOE",
    "notes": "DEBURR ALL EDGES",
    "sheet_size": "A4"
  }
}
```

All fields are optional. When omitted, the runner uses `AEROFORGE <TEMPLATE>`,
`AF-<TEMPLATE>`, revision `A`, material `NOT SPECIFIED`, project `AEROFORGE`,
approved by `NOT APPROVED`, notes `NONE`, and sheet size `A3`.
`sheet_size` accepts `A0`, `A1`, `A2`, `A3`, or `A4` in landscape orientation.
The title block and SVG/PDF/DXF sheet layout use the same dimensions and contain
the title, drawing number, revision, material, project, approver, notes, date,
sheet size, scale, sheet count, projection, and units. The date remains the
deterministic `DRAWING_DATE` convention. The drawing adapter parses the STEP
length-unit declaration fail-closed and imports geometry to millimetres; it
does not guess units from model size.

DXF includes a paper-space layout named `Sheet` with the sheet page setup and a
full-sheet viewport, six native linear dimensions on the front/top/right views,
and native diameter `DIMENSION` entities for full circular STEP edges that
appear face-on in an orthographic view. Equal diameters in one view are grouped
into one callout with a count prefix, such as `6X DIA 8.00` in SVG/PDF and
`6X <>` in DXF. Partial arcs such as corner fillets are ignored. SVG and PDF
show matching leader lines and callout text. PDF includes deterministic
Info metadata. Validation rejects unknown fields, non-string values, blank or
padded text, control characters, out-of-range lengths, unsupported sheet sizes,
wrong native dimension counts, mismatched circular dimension counts, and
missing SVG/PDF callout text. The resolved title block and sheet size are
recorded in `drawing.json` and in `manifest.drawing`. The wedge profile export
`wedge.dxf` remains separate from the engineering sheet files
`drawing.svg`, `drawing.dxf`, `drawing.pdf`, and `drawing.json`.

## Wiring and fail-closed behaviour

- `cad_runner.py` generates drawings for every template, including `wedge-2d`,
  publishes the four drawing files in the manifest, and removes stale drawing
  files before each attempt.
- `generate_drawings()` calls `export_dwg()` when a converter is configured.
  On success, `drawing.dwg` is added to the drawing folder, `drawing.json`
  gains an `exports.dwg` hash record, and `capabilities.dwg` reports
  `supported: true`, the converter kind, and the DWG version.
- The OpenCADStudio and ODA backends then run a second conversion from the DWG
  back to DXF. They compare dimensions (layer and measurement), text strings,
  core model-space entity counts, layer names, and layout names with the source
  DXF. On success, the `roundtrip` object in `exports.dwg` and `capabilities.dwg`
  records `verified: true`, the method (`opencadstudio_dwg_to_dxf` or
  `oda_dwg_to_dxf`), DXF version, and content counts. A content mismatch or a
  missing readback output fails closed.
- With no converter configured, `generate_drawings()` still succeeds and
  reports `capabilities.dwg.supported: false` with a reason. The job does not
  invent or publish a DWG file.
- If a converter is explicitly configured (`oda`, `opencadstudio`, `libredwg`,
  or a path) but is missing, or if conversion fails, emits an invalid DWG, or
  changes drawing content during an OpenCADStudio or ODA round trip, the
  operation fails closed. `export_dwg()` raises `DrawingError`, removes any partial or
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
- Inputs are staged in a temporary directory. The converter commands are fixed
  and use no shell. The timeout is 120 s for ODA, OpenCADStudio, and LibreDWG,
  and 60 s for a legacy custom command. Output symlinks are rejected.
- OpenCADStudio in a headless sandbox can print GPU probe warnings to stderr
  and still exit 0 with valid output. The adapter accepts that output only after
  the header check and semantic round trip pass.

## Limits

- Circular callouts are automatic diameter callouts for full circular edges.
  They are not associative feature dimensions, tolerance analysis, or GD&T.
  A circular feature that is edge-on in an orthographic view gets no callout in
  that view. Partial arcs are ignored.
- OpenCADStudio and ODA output get a semantic round trip that checks drawing
  content, but this is not a full proprietary DWG binary audit. ODA audit mode
  is enabled. LibreDWG 0.15 output has the dimension-rotation limitation
  described above; open LibreDWG output in the target CAD application before
  production use. LibreDWG does not provide a semantic round-trip claim in
  AeroForge.
- Only R2018 (OpenCADStudio and ODA) and R2000 (LibreDWG) output versions are
  requested. Other DWG versions are not exposed.
- OpenCADStudio is a GPL-3.0 external engine. The project owner's stated
  agreement with its maintainers permits use. Keep source and notice
  attribution if the engine is distributed. No binary is copied into or bundled
  with the repository.
- The browser 2-D CAD Studio still exports DXF/SVG/JSON locally. It does not
  produce DWG.

## Verification

### Real ODA File Converter and GNU LibreDWG verification 2026-12-24

- **ODA File Converter 27.11** Linux x86-64 AppImage, 81,304,056 bytes,
  SHA-256 `1a6dfa8e944ff544957df73b752db32129721a98fc7897f272783634a47760ce`.
  The sandbox has no root, so the test supplied Ubuntu 24.04 runtime libraries
  (GLX/EGL/OpenGL, X11-XCB, fontconfig, xcb-cursor, and Xvfb 21.1.12) from
  extracted packages and ran the AppImage with its bundled library directory
  first. A normal install needs `xvfb`, `xvfb-run`, and the apt packages listed
  under Configuration.
- **Real ODA conversion:** the adapter drawing for an 80 x 50 x 10 mm plate with
  a 12 mm through hole produced an 89,240-byte `drawing.dxf` and a 22,530-byte
  `drawing.dwg` with header `AC1032`. ODA DWG-to-DXF readback produced a
  138,512-byte DXF. The adapter's semantic signature matched exactly for
  dimensions (7), texts (30), entity counts, layers, and layouts; ezdxf audit
  reported 0 errors. The round-trip record is `verified: true` with method
  `oda_dwg_to_dxf`.
- **GNU LibreDWG 0.15** built from the 21.3 MB source release with
  `--disable-bindings --disable-docs --disable-shared`. `dxf2dwg --as r2000`
  converted the same drawing to a 30,576-byte `drawing.dwg` with header
  `AC1015` and exit status 0 (warnings on stderr). `dwg2dxf` read it back with
  exit status 0 and an ezdxf audit of 0 errors. Texts (30), entity counts
  (including 7 `DIMENSION` entities), layers, layouts, and dimension block
  labels matched. The rotation angle of the three vertical linear dimensions
  changed from 90 degrees to 0 on readback, so their `get_measurement()` value
  became 0 instead of 10, 50, and 10. Default, r2000, r2004, and r2018 output
  variants showed the same limitation. AeroForge therefore records no
  semantic round-trip claim for LibreDWG.
- **Focused Python run:** `tests.test_drawing_adapter` and
  `tests.test_dwg_real_converter` passed **28 tests in 8.479 s**, with 1
  skipped (the OpenCADStudio test because that AppImage was not present in the
  fresh sandbox). Both the real ODA and real LibreDWG tests passed. Fake ODA
  tests cover round-trip mismatch and missing readback failure. A later run
  using the script-installed ODA `.AppImage` path (so the adapter used
  `APPIMAGE_EXTRACT_AND_RUN=1` and `xvfb-run`) and the script-built LibreDWG
  passed **28 tests in 6.643 s**, with the same 1 skipped. The sandbox supplied
  Ubuntu runtime libraries through a temporary `xvfb-run` wrapper; CI installs
  the apt packages instead.
- **Setup script:** `scripts/setup-dwg-engines.sh --oda-only` downloaded and
  checksum-verified the AppImage into a fresh tools folder and wrote `env.sh`
  with status 0. `--libredwg-only` downloaded the pinned source, built it with
  `AEROFORGE_BUILD_JOBS=1`, and installed `dxf2dwg` and `dwg2dxf` 0.15 in a
  fresh tools folder; both binaries and `env.sh` were present. The script is
  syntax-checked with `bash -n`.
- **CI:** `integration-contracts` now installs Xvfb and Qt runtime libraries,
  installs OpenCADStudio, runs `scripts/setup-dwg-engines.sh` for ODA and
  LibreDWG, and sets `AEROFORGE_TEST_ODA` and `AEROFORGE_TEST_LIBREDWG`. The
  job timeout is 25 minutes because LibreDWG builds from source. This workflow
  change was not run in GitHub Actions from this sandbox.

### Real OpenCADStudio verification 2026-12-23

- Engine: OpenCADStudio `2026.52`, revision `a9f1cba740f1`, commit date
  `2026-12-21`, release profile, Linux x86_64 AppImage (131 MB). The binary was
  downloaded to `/tmp/dwg-engine` and is not in the repository.
- Command: `OpenCADStudio.AppImage --export drawing.dxf drawing.dwg --target-version 2018`
  with `APPIMAGE_EXTRACT_AND_RUN=1` (no FUSE). The same path worked from the
  extracted `squashfs-root/AppRun`.
- Input: real adapter drawing for a 40 x 24 x 8 mm box on A3. `drawing.dxf` was
  78,388 bytes (R2018, `AC1032`). OpenCADStudio wrote `drawing.dwg` of 31,470
  bytes with header `AC1032` and SHA-256
  `dbb1793e784a789ca633a3603b7ce0260fc51a12566c74211f83383e3bc8a28e`.
- Readback: `OpenCADStudio.AppImage --export drawing.dwg readback.dxf --target-version 2018`
  exited 0 and wrote a 150,514-byte R2018 DXF. The source and readback both had
  6 native dimensions on layer `DIM`, 30 matching title texts, 39 polylines,
  the drawing layers `OUTLINE`, `HIDDEN`, `DIM`, `TITLE`, and `BORDER`, and
  layouts `Model`, `Sheet`, and `Layout1`. ezdxf audit reported 0 errors.
- A second real test used an 80 x 50 x 10 mm plate with a 12 mm through hole.
  It preserved 7 native dimensions (6 linear plus 1 diameter) and the
  `DIA 12.00` SVG callout. OpenCADStudio adds a `VIEWPORTS` layer on readback;
  the comparison ignores `VIEWPORTS` and `Defpoints`.
- Headless stderr printed GPU probe warnings (`probe vulkan: FAILED`, `probe gl:
  FAILED`, compatibility renderer fallback) and exit status was 0. Output
  validation and the semantic round trip passed.
- Focused Python run: **25 tests OK** in 9.169 s with
  `tests.test_drawing_adapter` and `tests.test_dwg_real_converter`, including
  fake ODA/LibreDWG tests, fake OpenCADStudio selection/mismatch tests, and the
  real OpenCADStudio round-trip test. The real test skips when no converter is
  configured or on `PATH`.

CI now installs OpenCADStudio in `integration-contracts`, and the same job runs
`scripts/setup-dwg-engines.sh` for ODA and LibreDWG. No Ubuntu 24.04 apt
package was verified for OpenCADStudio in this sandbox (`sudo` is disabled); use
the release AppImage above. ODA and LibreDWG real verification is in the
2026-12-24 section above.

### Earlier converter verification

On 2026-12-23, 100 focused Python tests passed across the CAD, CAM, drawing,
runner, API, and advanced job suites. This includes 11 drawing adapter tests and
9 runner tests that use fake ODA File Converter and LibreDWG CLIs to check
command arguments, R2018/R2000 header validation, ODA non-zero-exit handling,
legacy custom command compatibility, optional runner publication, stale DWG
cleanup, and fail-closed errors with no converter or a broken converter. At
that time no real ODA or LibreDWG binary was available; the OpenCADStudio,
ODA, and LibreDWG sections now cover the real engines.

### Drawing sheet and circular callout update 2026-12-23

Wedge jobs now generate and publish `drawing.svg`, `drawing.dxf`,
`drawing.pdf`, and `drawing.json` while keeping `wedge.dxf`. The drawing config
adds fail-closed `project`, `approved_by`, and `notes` fields. Full circular
STEP features produce native DXF diameter dimensions and matching SVG/PDF
callouts; equal diameters in one view are grouped once. Focused tests cover
flange, bracket, and single-hole plate callouts, missing native circular
dimension rejection, missing SVG callout rejection, wedge sheet publication,
and the extended title block. At that time no real ODA or LibreDWG binary was
installed; the 2026-12-24 section above now covers both.

### Hardening update 2026-12-23

The full Python suite passed **309 tests OK (29 skipped)**. Drawing tests cover
A0–A2 sheets in addition to A3/A4, the paper-space `Sheet` layout, six native
linear dimensions, deterministic PDF metadata, STEP unit parsing fail-closed at
unit boundaries, millimetre and metre STEP import-to-drawing scaling, stale
output removal before field validation, and removal of every drawing output
when rendering or a configured DWG conversion fails. Real OpenCADStudio
conversion is verified above. Real ODA and LibreDWG conversion is verified in
the 2026-12-24 section above.
