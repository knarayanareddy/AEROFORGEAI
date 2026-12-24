# External engine and runtime matrix

**Reviewed:** 2026-12-24

**Status:** inventory for engineering planning; **not legal advice**.

The Google Drive production-integration review proposes several external projects.
Only the engines already represented in this repository are included as current
runtime dependencies. Candidate tools are recorded so a future implementation
does not silently turn a catalogue mention into a shipped dependency.

| Tool / component | Current role | Boundary | Version / identity | License or evidence status |
| --- | --- | --- | --- | --- |
| React/Vite cockpit | Static UI and offline Euler tier | In-process browser bundle | Versions in `package-lock.json` | Existing application dependencies; run `npm audit` in CI. |
| CadQuery + OCP | Optional STEP generation in the external adapter | Separate Python process/container | CadQuery `2.5.2`, OCP `7.7.2` in `integration/requirements.lock` | Package metadata is inventory only. Native OCP distribution/linking needs counsel review. |
| CADAM OpenSCAD WASM | Browser-local 3-D modelling | Vendored unchanged in `public/vendor/cadam/`; short-lived browser Web Worker | CADAM `master`; OpenSCAD `2025.03.25.wasm24456` | CADAM GPL-3.0; OpenSCAD GPL-2.0-or-later. Owner states a licence agreement with the CADAM maintainers (reaffirmed 2026-12-24). Notices and hashes: `public/vendor/cadam/ATTRIBUTION.md` and `docs/asset-provenance.md`. |
| OpenCADStudio | Optional real DWG converter (DXF to DWG and DWG to DXF round trip) | Separate operator-installed executable; binary not in the repository | `v2026.52` Linux x86-64 AppImage, SHA-256 `54dceabcd952c91dbebb3bd24a0df56ae23c7594422af32238f12c8d8f1db275` | GPL-3.0. Owner states a licence agreement with the maintainers (reaffirmed 2026-12-24). Real round trip verified locally; see `docs/dwg-export.md` and `docs/asset-provenance.md`. |
| OpenCADStudio web build | Optional embedded CAD workspace in a same-origin iframe | Fetched separately into gitignored `vendor/opencadstudio-web/`; not in the single-file bundle | `v2026.52` web zip, SHA-256 `4b3b8a747e2970527df5ad51bea52fed85b5c7d8d705d5e665d6aa0b2b8797e4` | GPL-3.0-or-later. Owner states a licence agreement with the maintainers (reaffirmed 2026-12-24). Notices and source offer are kept with the build; see `docs/opencadstudio-web-embed.md`. |
| ODA File Converter | Optional real DWG converter (DXF to DWG and DWG to DXF round trip) | Separate operator-installed executable; binary not in the repository; `scripts/setup-dwg-engines.sh` downloads it | `27.11` Linux x86-64 AppImage, SHA-256 `1a6dfa8e944ff544957df73b752db32129721a98fc7897f272783634a47760ce` | Proprietary; ODA FAQ says the free download is for non-commercial use by non-members; commercial use requires an ODA agreement. Real round trip verified locally on 2026-12-24; see `docs/dwg-export.md`. |
| GNU LibreDWG | Optional real DWG converter (DXF to DWG and DWG to DXF readback) | Separate operator-installed executable built from source; binary not in the repository; `scripts/setup-dwg-engines.sh` builds it | `0.15` source release, SHA-256 `916801cc25e5a549ce3d64819c5e37d50e326169294783284d4b03a354cf5bee` | GPLv3 or later. Real R2000 conversion verified locally on 2026-12-24; readback loses the rotation angle of vertical linear dimensions. See `docs/dwg-export.md`. |
| Solidcraft render catalog | STL preview theme metadata | Small JSON excerpts bundled in `src/assets/solidcraft/render-catalog/` | Solidcraft commit `d6788740ea3ed1576cd618538128109ee891b7ad` | MIT OR Apache-2.0; notices and licence texts included. Not covered by the CADAM/OpenCADStudio agreement. No brand or artwork assets used. |
| Gmsh | Optional external meshing adapter | Separate Python process/container | `4.13.1` | Gmsh is treated as GPLv2+ in the existing due-diligence note. Confirm obligations for the exact distribution mode. |
| SU2 | Optional external CFD runner | Fixed executable/process; never request-controlled | `8.6.0`; release archive SHA-256 is checked by the container/runner scripts | Verify the exact source release and bundled-library notices before distribution. |
| FastAPI/SQLite harness | Local development job transport | Loopback-only by default | Python 3.11; exact lock in `integration/requirements.lock` | Not a production service; no identity, tenant isolation, remote TLS or durable object store. |
| CalculiX | FEA candidate from the review | **Not present** | Not selected or pinned | Do not add until structural scope and legal/distribution review are approved. Separate-process boundary required if adopted. |
| FEniCSx / AgentFEM | FEA candidate from the review | **Not present** | Not selected or pinned | Candidate only. Requires a benchmark bake-off and dependency/license review. |
| build123d | CadQuery alternative in the review | **Not present** | Not selected or pinned | Time-boxed adapter spike only if it provides measurable value. |
| Manifold | Mesh-only boolean/check candidate | **Not present** | Not selected or pinned | May be considered for STL/3MF previews; never treat mesh output as B-rep or CFD/FEA geometry. |
| OrcaSlicer / PrusaSlicer | Optional printed test-article path | **Not present** | Not selected or pinned | AGPL tools would run as separate processes. Skip unless fabrication of non-flight test articles is actually in scope. |

## Rules for adding a tool

1. Record exact source/release, platform, image digest and artifact hashes before
   calling a run reproducible. A floating container tag is not an identity.
2. Keep GPL/AGPL or native-engine processes behind an explicit adapter boundary;
   do not import or link them into the static UI without a reviewed distribution
   plan.
3. Add a smoke test and an analytic or independently reviewed benchmark before
   showing the tool's output in a production panel.
4. Record the license text, notices, source-offer obligations and the intended
   distribution mode. A PyPI metadata field is not a legal conclusion.
5. If a source, allowable, standard edition or license review is missing, expose
   the result as `UNAVAILABLE` or keep the feature in the scaffold/offline tier.

See [`docs/integration-due-diligence.md`](./integration-due-diligence.md) and
[`docs/mock-inventory.md`](./mock-inventory.md) for the evidence and feature
status that accompany this matrix.
