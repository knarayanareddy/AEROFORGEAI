# CAD geometry kernel options — technical evaluation

**Status date:** 2026-12-23
**Status:** Research only. No kernel package was installed, built, or benchmarked
in this sandbox, and no license review has been done.
**Scope:** Kernel and engine choices for a CAD editor with capabilities
comparable to OpenCADStudio, as a foundation for later CAM and FEA. The
architecture, parity matrix, and delivery phases are in
[`docs/cad-editor-parity-plan.md`](cad-editor-parity-plan.md); this document
covers only the geometry kernel/engine evaluation.

## Short answer

Do not write a B-rep kernel from scratch. The only mature open-source full
B-rep kernel is OpenCASCADE Technology (OCCT), and it is already the kernel
behind AeroForge's CadQuery backend.

Recommended path, in order:

1. **Use the server-side CadQuery/OCP + Gmsh service as the geometry engine of
   record.** Extend it from two fixed templates to a typed feature-tree document
   schema. This gives accurate B-rep and STEP for CAM/FEA without changing the
   browser release.
2. **Use OpenCADStudio as an optional separate editor program** through the
   same-origin sidecar bridge (`docs/opencadstudio-plugin-integration.md`) for
   full DWG/DXF/STEP editing parity. It is GPL-3.0; keep it as a separate
   program and do not copy its source into AeroForge without a license decision.
3. **Consider a browser OCCT WebAssembly kernel later**, behind an explicit
   bundle, CSP, and license gate. `occt-wasm`, `brepjs`, `replicad`, and
   `libcascade` are credible; choose only after a measured spike. Expect
   4–9 MB of compressed WASM plus license notices, which conflicts with today's
   single-file static build.
4. **Reject** a new from-scratch kernel, stale `opencascade.js` as a new
   dependency, mesh-only CSG for CAM/FEA, Fornjot, and copying OpenCADStudio
   source while AeroForge has no license file.

## AeroForge constraints that shape the choice

- Static single-file React/TypeScript release: `vite-plugin-singlefile` inlines
  script and CSS into `dist/index.html` (590 kB, 178 kB gzip in the last local
  build); `scripts/build-production.mjs` enforces a production bundle check.
- Strict CSP (from `scripts/generate-static-headers.mjs`): `default-src 'none'`,
  hashed inline `script-src`, `connect-src 'self'`, `worker-src 'self' blob:
  data:`, `frame-ancestors 'none'`, `object-src 'none'`. The headers set
  `Cross-Origin-Opener-Policy: same-origin` but not
  `Cross-Origin-Embedder-Policy`, so multi-threaded WASM builds that need
  `SharedArrayBuffer` would need a headers change.
- Python backend pins `cadquery==2.5.2` and `gmsh==4.13.1`
  (`integration/pyproject.toml`), with STEP re-import QA, tag-driven Gmsh
  meshing, and manifest hashes for `wedge-2d` and `mounting-bracket-3d`.
- No new npm dependencies in the current release, and no Rust toolchain in this
  sandbox.
- No `LICENSE` file at the repository root. Without one, the repo defaults to
  all rights reserved. Adding GPL-3.0 code, or distributing LGPL WASM, is a
  legal decision before it is a technical one.

## OCCT licensing in one paragraph

OCCT 6.7.0 and later is **LGPL-2.1-only with the OCCT exception 1.0**, or a
commercial license from Open Cascade. The exception only lets object code
incorporate material from OCCT headers and be distributed under other terms
with prominent notice; it is not a permissive license for copying OCCT source.
LGPL obligations still include notice, supplying the OCCT license and sources,
and letting users replace the library. Sources:
[Open CASCADE license discussion](https://github.com/Open-Cascade-SAS/OCCT/discussions/1748),
[OCCT public license text](https://occt3d.com/dev/doc/overview/html/occt_public_license.html),
[SPDX OCCT-exception-1.0](https://spdx.org/licenses/OCCT-exception-1.0.html),
[Open Cascade licensing](https://dev.opencascade.org/resources/licensing).

## Browser OpenCascade WASM candidates

| Option | License (wrapper / kernel) | Version status (2026-12) | Approx. download | API / capability notes |
| --- | --- | --- | --- | --- |
| **occt-wasm** | Wrapper MIT/Apache-2.0; compiled WASM LGPL-2.1-only with OCCT exception | Active; v5.28.0 on 2026-12-15; OCCT 8.0.1 | ~4.5 MB brotli (README); brepjs docs list ~6.7 MB compressed | 170+ facade methods: primitives, booleans, fillets/chamfers, extrude/revolve/sweep/loft, shell/offset, STEP/STL/BREP, tessellation, XCAF, face/edge history (face-and-some-edge limits reported below). Single-threaded kernel; `OcctWorker` via Comlink. No IGES. Needs WASM SIMD, tail calls, exceptions (Chrome/Edge 114+, Safari 17.2+, Firefox 121+). |
| **brepjs** | Apache-2.0 (library); uses `occt-wasm` | Active; v20.31.0 on 2026-12-07; fast major version changes | ~80 kB gzip JS + occt-wasm WASM | Higher-level TypeScript B-rep API (parametric sketches, features, measurement, STEP/STL/OBJ/glTF/3MF/DXF/SVG). Swappable kernel adapter; `brepkit` is a beta Rust kernel and not recommended for production. |
| **replicad** | MIT (replicad); `replicad-opencascadejs` LGPL-2.1-only | Active; replicad 1.2.x, `replicad-opencascadejs` 1.2.1; OCCT 8.0.1 | ~4.84 MB brotli trimmed (independent measurement below) | Code-CAD API (sketch, extrude, fillet, booleans), STEP/STL export, raw OCCT via `getOC()`. Its own API does not expose builder history; raw `getOC()` can. Single build and `multi` thread build; worker recommended. |
| **libcascade** | LGPL-2.1 + OCCT exception (WASM); toolchain | Active; v3.x, OCCT 8 | Full prebuilt ~8.22 MB brotli raw / 42.7 MB raw; trimmed build ~4.34 MB brotli per independent test | Raw OCCT classes through embind (5,348 classes in V3), `single` and `multi` variants. Multi-threaded variant needs COOP/COEP and `SharedArrayBuffer`; single works without isolation. Custom builds via `@libcascade/toolchain`. |
| **opencascade.js** | LGPL-2.1 | Stable 1.1.1 (2020); beta 2.0.0 in 2023; last commit 2023-08; maintained successor is libcascade | ~9.1 MB compressed full build (project docs) | Near-complete raw OCCT bindings; manual `.delete()` memory handling. Older toolchain; not recommended as a new dependency. |
| **@bitbybit-dev/occt** | TypeScript MIT; kernel is closed-source C++ linking OCCT (LGPL) | Active | Not measured here | Independent of rendering frameworks (Babylon/Three/WebGL); worker package available. The kernel layer source is not published, so audit/relink obligations depend on the NOTICE and relink materials. Less suitable as the primary kernel when source review matters. |
| **CascadeStudio** | MIT project | Active; OCCT 8.0 | Not measured here | Full browser CAD IDE with JS/OpenSCAD scripting, `window.CascadeAPI`, and a reusable `cascade-core` package; useful as an architectural reference and a prototype testbed. |
| **occt-import-js** | LGPL-2.1 | Import only | Small | STEP/IGES/BREP import to triangulated JSON; no modeling. Useful only for a read-only STEP preview. |

Sources: [occt-wasm](https://github.com/andymai/occt-wasm),
[occt-wasm releases](https://github.com/andymai/occt-wasm/releases),
[brepjs](https://github.com/andymai/brepjs),
[brepjs size/compatibility](https://brepjs.dev/integration/compatibility),
[brepjs stability](https://brepjs.dev/introduction/stability),
[replicad package.json](https://github.com/sgenoud/replicad/blob/main/packages/replicad/package.json),
[replicad-opencascadejs](https://www.npmjs.com/package/replicad-opencascadejs),
[replicad OCCT 8 migration](https://github.com/sgenoud/replicad/blob/main/docs/occt-v8-migration.md),
[libcascade](https://libcascade.xyz/),
[libcascade multi-threading](https://www.libcascade.xyz/docs/package/guides/multi-threading),
[opencascade.js](https://github.com/donalffons/opencascade.js),
[OpenCascade.js size note](https://ocjs.org/docs/getting-started/file-size),
[Bitbybit OCCT](https://www.npmjs.com/package/@bitbybit-dev/occt),
[CascadeStudio](https://github.com/zalo/CascadeStudio),
[caddy native-bindings comparison](https://github.com/markmals/caddy/blob/main/docs/native-bindings.md).

Independent comparison (third-party ADR, 2026-09/10, measured on one laptop in
headless Chromium and Node, not reproduced here) reports:

- WASM raw / brotli: libcascade prebuilt 42.7 / 8.22 MB; own trimmed libcascade
  19.9 / 4.34 MB; replicad 23.0 / 4.84 MB; brepjs + occt-wasm 22.3 / 4.76 MB.
- All ran the same box → fillet → hole → tessellate → STL/STEP → re-import
  scenario and passed; all worked without `SharedArrayBuffer`.
- Topological history: raw OCCT (libcascade, replicad through `getOC()`)
  named 11/11 faces; occt-wasm named 7/11 because it tracks face history only,
  not edge history (fillet faces lost names). brepjs compensates with a naming
  model but has no edge history.
- Memory: occt-wasm had 0 KB heap growth over 4000 rebuilds with disposal;
  replicad leaked ~446 KB per rebuild; libcascade had leaks in some OCCT
  classes (reported fixed upstream in libcascade 3.1.0, 2026-10-13).
- Recommendation in that ADR: a trimmed libcascade build with a C++ facade owns
  OCCT memory and exposes history; do not depend on replicad/brepjs for that
  product.

Sources: [extrudo ADR-0001](https://raw.githubusercontent.com/zoltanf/extrudo/main/docs/adr/0001-geometry-kernel.md).

This matters for a CAD editor with CAM/FEA goals: stable topological naming
(faces/edges that survive rebuilds) is needed for constraints, sketches on
faces, and persistent selections. A high-level wrapper without edge history is
a prototyping tool, not a full editor foundation.

## Native and server-side options

| Option | License | Deployment | Strengths | Limits for AeroForge |
| --- | --- | --- | --- | --- |
| **CadQuery + OCP/OCCT server (current)** | CadQuery Apache-2.0; OCP/OCCT LGPL-2.1 + exception | Python service, already in repo | Exact B-rep, booleans, fillets, STEP/DXF/STL import/export, QA, Gmsh meshing; no browser bundle cost; already verified locally. Current upstream (2026-12): CadQuery 2.8.0 (requires OCP < 8), OCP 8.0.2.0 (2026-12-20); repo pins older CadQuery 2.5.2. | Fixed templates only today; typed feature-tree contract and more operations must be built; server round-trip needed; interactive latency depends on deployment. |
| **OpenCADStudio desktop sidecar** | GPL-3.0-or-later | Desktop/service sidecar via loopback REST/MCP | Real 2D/3D editor, DWG/DXF read/write, STEP B-rep, 700+ commands, GPU viewport, native editing; quickest path to editing parity. | GPL-3.0 separation decision; ~desktop app / ~300 MB web build; needs pinned binary, staging tests; not embeddable in React; copying its Rust kernel source into AeroForge triggers copyleft. |
| **FreeCAD headless** | LGPL-2.0-or-later (FreeCAD 26.3, 2026-12-03) | Desktop/headless process | Full parametric modeler, Part workbench over OCCT, Python API, many workbenches. | Large application dependency; headless scripting/GUI split is heavy; license notice/source obligations; not a small service. |
| **OCCT native server (own C++/Python wrapper)** | LGPL-2.1 + exception | Server or sidecar | Full OCCT toolkit, high performance, mature exchange translators. | More build/ops work than CadQuery; still server-side, not offline browser. |
| **Rust kernels** (truck/monstertruck, csgrs, arris, brepkit) | truck/monstertruck Apache-2.0; others vary | Native/WASM possible | Memory safety, WASM-friendly, active research; truck/monstertruck target WebGPU. | Not production-grade full B-rep: truck has limited fillets and reported boolean gaps (box − cylinder fails on monstertruck 0.3.3 in one 2026 report); csgrs/HyperBRep are early and STEP only in a declared mapping domain; arris and SMLib are new/early; Fornjot shut down 2026-06-19; brepkit is beta. No CAM/FEA track record comparable to OCCT. |
| **Write a kernel from scratch** | — | — | Full control. | Years of work; B-rep booleans, tolerances, fillets, STEP exchange, and meshing are the hardest parts of CAD. Not a sensible route. |

Sources: [CadQuery import/export docs](https://cadquery.readthedocs.io/en/latest/importexport.html),
[OCP releases](https://github.com/CadQuery/OCP/releases/tag/8.0.2.0),
[CadQuery update summary](https://hivebook.wiki/wiki/cadquery-python-parametric-cad-on-the-opencascade-kernel),
[FreeCAD downloads](https://www.freecad.org/downloads.php),
[OpenCADStudio](https://github.com/HakanSeven12/OpenCADStudio),
[Fornjot shutdown](https://fornjot.app/),
[monstertruck](https://crates.io/crates/monstertruck),
[csgrs](https://github.com/timschmidt/csgrs),
[arris SEED](https://github.com/arris-labs/arris/blob/main/SEED.md),
[OCCT kernel landscape](https://cadfrontier.com/articles/occt-open-source-cad-kernel?lang=en),
[SMLib and OCCT](https://opensourcecad.nl/en/what-is-smlib-and-how-does-it-relate-to-occt/),
[brepjs kernel options](https://brepjs.dev/concepts/kernels).

## Fit against AeroForge constraints

| Option | Single-file static release | Strict CSP today | Server/Python fit | New npm/toolchain | CAM/FEA readiness |
| --- | --- | --- | --- | --- | --- |
| CadQuery/OCP server, extended | No change | No change | Direct extension of existing job service | None for browser | Good for exact STEP → Gmsh; needs feature schema and tests |
| OpenCADStudio sidecar | No change | No change | New bridge module | External GPL binary | Good for manual CAD edits; exported STEP still needs QA and meshing |
| occt-wasm / brepjs WASM worker | Needs separate `.wasm` asset (breaks one-file property) or large inline data; service worker/precache possible | Needs CSP review for WebAssembly compilation (for example a `'wasm-unsafe-eval'` script-source allowance) plus a same-origin WASM fetch; worker-src already allows self/blob; single-threaded avoids COOP/COEP changes | Optional offline mode; server remains source of record | 4–7 MB download, LGPL notices, Vite config changes | Useful for interactive edits/measure; still export STEP and run Gmsh on backend for FEA |
| libcascade trimmed build | Same as above; custom build needs Docker/Emscripten | Same as above; multi variant needs COOP/COEP | Same | 4–9 MB + custom facade/toolchain | Same; strongest history option if a custom facade is built |
| opencascade.js | Same | Same | Same | ~9 MB, stale | Not recommended |
| Rust kernel | Would need Rust toolchain + WASM | Same | New language in stack | Toolchain + maturity risk | Not ready for CAM/FEA |

The single-file release is the main conflict. A browser WASM kernel cannot be
inlined without a large base64 payload or changing the release to multiple
assets; `connect-src 'self'` is fine for a same-origin `.wasm` file, but the
current release is deliberately one HTML file plus hashed headers. Treat any
browser kernel work as a release-profile change, not a small plugin.

## Recommendation and decision gates

**Recommended target architecture**

- **Geometry of record:** Python backend with CadQuery/OCP and Gmsh. Replace the
  two-template-only API with a typed CAD document/feature tree (sketch,
  extrude, revolve, boolean, fillet/chamfer, hole, shell) that compiles to
  CadQuery, runs STEP re-import QA, writes tags/manifests, and feeds the same
  hash-verified job/artifact pipeline. This also gives CAM/FEA a deterministic
  input: verified STEP/B-rep and controlled tessellation/mesh.
- **Full editing parity now:** OpenCADStudio sidecar bridge, with GPL-3.0 kept
  as a separate program, pinned binary, loopback-only REST/MCP, server-held
  token, work-folder confinement, immutable inputs, new hashed outputs. If
  OpenCADStudio's code is ever merged into AeroForge, first adopt a GPL-3.0
  license or obtain a compatible license; do not copy code piecemeal.
- **Browser interactivity later:** an OCCT WASM worker (`occt-wasm` or a
  trimmed libcascade build with a C++ memory/history facade) only after the
  gates below. Choose based on measured needs: topological naming requires
  full edge/face history, which currently favors a raw/facade build over
  brepjs or occt-wasm alone.
- **Do not build a kernel from scratch.** Also do not upgrade CadQuery to
  OCCT 8 casually: CadQuery 2.8.0 pins OCP < 8 while OCP 8.0.2 is current;
  align server versions with an explicit compatibility test.

**Spikes and gates before any dependency or release change**

1. **License gate:** decide the AeroForge license; get counsel review for
   GPL-3.0 sidecar separation and LGPL-2.1 WASM notice/relink obligations.
2. **Bundle/CSP gate:** prototype a WASM worker in a branch; measure brotli
   size, cold start, memory growth with repeated rebuilds, and whether the CSP
   and single-file release can stay honest (likely needs multi-asset hosting).
3. **Geometry gate:** run the same box → fillet → hole → tessellate → STL →
   STEP → re-import scenario plus a bracket-like part; verify watertight solid,
   volume/area, edge/face history, and STEP round-trip against the current
   CadQuery output.
4. **CAM/FEA gate:** export STEP from both the server CadQuery path and the
   candidate kernel; confirm Gmsh mesh gates and downstream CAM toolpath input
   assumptions; do not claim validation until real meshes and solver tests run.
5. **Sidecar gate:** pinned OpenCADStudio desktop build + loopback REST/MCP,
   managed work folder, open/edit/export with returned SHA-256 differing from
   the input and verified on re-download; record the exact version and digest.
6. **Version gate:** pin every package/toolchain/binary with SHA-256 and record
   SBOM/provenance; keep the current fail-closed production flags until then.

## Not verified in this sandbox

- No npm package, WASM build, Rust crate, or desktop CAD binary was installed
  or executed; no sizes or speeds were measured here. All sizes, versions, and
  benchmark numbers come from the cited sources, including the third-party
  extrudo ADR measurements (a different project and laptop).
- Recent package versions (occt-wasm 5.28.0, brepjs 20.31.0, replicad 1.2.x,
  OpenCADStudio v2026.52 web bundle, OCCT 8.0.2, CadQuery 2.8.0/OCP 8.0.2.0)
  reflect sources dated 2026-12-20 to 2026-12-23 and will change.
- No license review was performed. No browser WASM spike was run under this
  repo's strict CSP or single-file packaging.
- No OpenCADStudio desktop process, REST/MCP bridge, CAM toolpath run, or FEA
  solve was executed. The current repo still supports only the two fixed CAD
  templates as its server-side CAD geometry path.
