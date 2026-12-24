# Third-party asset and engine provenance

**Date:** 2026-12-24
**Status:** Implementation record. This file records sources, notices, and the
owner's permission statement. It is not a separate legal opinion.

## Owner permission record

The repository owner states that a license agreement has been reached with the
CADAM and OpenCADStudio maintainers. The owner instructed that assets and
engines from CADAM, OpenCADStudio, and compatible projects such as Solidcraft
may be used to complete AeroForge. This permission statement is repeated here so
later work does not lose it. Third-party license texts and attribution remain in
the repository; the owner remains responsible for confirming that the specific
agreement covers the intended distribution and commercial terms.

## Assets and engines used

### CADAM / OpenSCAD WASM (browser 3-D modelling)

- Source project: <https://github.com/Adam-CAD/CADAM>, branch `master`.
- Files vendored unchanged under `public/vendor/cadam/`: `openscad.js`,
  `openscad.wasm` (~9.6 MB), `openscad.d.ts`, and `SOURCE-OFFER.txt`.
- Runtime provenance: OpenSCAD `2025.03.25.wasm24456` (git `ce5039f8a`),
  GPL-2.0-or-later, shipped inside CADAM's GPL-3.0 combined work.
- CADAM license text and file hashes: `public/vendor/cadam/LICENSE` and
  `public/vendor/cadam/ATTRIBUTION.md`.
- Use: short-lived browser Web Worker compiles user-supplied OpenSCAD source to
  STL. It runs locally, calls no LLM, and makes no remote network request. The
  production release stages the runtime under `vendor/cadam/` with SHA-256
  checksums.

### OpenCADStudio (DWG conversion engine)

- Source project: <https://github.com/HakanSeven12/OpenCADStudio>, GPL-3.0.
- Binary release used for verification: `v2026.52` Linux x86-64 AppImage,
  SHA-256 `54dceabcd952c91dbebb3bd24a0df56ae23c7594422af32238f12c8d8f1db275`.
- The binary is **not** committed to this repository. It is an optional
  operator-installed converter selected by `AEROFORGE_DWG_CONVERTER=opencadstudio`
  or an executable path. The drawing adapter writes R2018 DWG and reads it back
  to DXF to check dimensions, texts, entity counts, layers, and layouts.
- Verification and configuration: `docs/dwg-export.md` and
  `integration/tests/test_dwg_real_converter.py`.

### ODA File Converter (DWG conversion engine)

- Source project: <https://www.opendesign.com/guestfiles/oda_file_converter>.
- Binary release verified: `27.11` Linux x86-64 AppImage, 81,304,056 bytes,
  SHA-256 `1a6dfa8e944ff544957df73b752db32129721a98fc7897f272783634a47760ce`.
- The binary is **not** committed. `scripts/setup-dwg-engines.sh` downloads it
  into a user-owned tools folder and verifies the checksum. It is proprietary
  freeware: ODA's FAQ says non-members may use the free download for
  non-commercial applications only; commercial use requires an ODA agreement.
- Verification and configuration: `docs/dwg-export.md`.

### GNU LibreDWG (DWG conversion engine)

- Source project: <https://github.com/LibreDWG/libredwg> and
  <https://www.gnu.org/software/libredwg/>, GPLv3 or later.
- Source release built for verification: `0.15` tarball,
  SHA-256 `916801cc25e5a549ce3d64819c5e37d50e326169294783284d4b03a354cf5bee`.
- The binaries are **not** committed. `scripts/setup-dwg-engines.sh` builds
  `dxf2dwg` and `dwg2dxf` from the pinned source under a user-owned tools
  folder. Real R2000 conversion is verified, with a documented readback
  limitation on rotated vertical dimensions.
- Verification and configuration: `docs/dwg-export.md`.

### Solidcraft render catalog (shaded preview themes)

- Source project: <https://github.com/tangency-labs/solidcraft>, code and
  render catalog under MIT OR Apache-2.0.
- Small excerpts of `materials.json`, `lighting.json`, `quality-presets.json`,
  and `capabilities.json` from commit
  `d6788740ea3ed1576cd618538128109ee891b7ad`, stored under
  `src/assets/solidcraft/render-catalog/`.
- License texts and source entries: `src/assets/solidcraft/render-catalog/NOTICE.md`,
  `LICENSE-MIT.txt`, and `LICENSE-APACHE.txt`.
- No Solidcraft branding, logo, app icon, interface artwork, fonts, binary, or
  code is included. The brand licence applies only to excluded brand artwork.

## Boundaries

- No OpenCADStudio, ODA File Converter, or GNU LibreDWG binary, CADAM
  application source, OpenSCAD binary outside the vendored CADAM directory, or
  Solidcraft binary is committed.
- Browser CAD and CAM features still run offline. OpenSCAD source is explicit
  user input; no model-generated code executes silently.
- The root AeroForge `LICENSE` choice for original repository code remains an
  owner decision; this record does not replace it.
