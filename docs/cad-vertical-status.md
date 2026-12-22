# CAD vertical status

**Status date:** 2026-12-22
**Branch:** `freebuff/cad-vertical`

This branch implements a deterministic, constrained parametric CAD vertical on
the existing pinned CadQuery 2.5.2 / OpenCascade and Gmsh 4.13.1 stack. The
local path now runs end to end: typed request or deterministic prompt -> job
API -> `cad-parametric` engine -> CadQuery geometry -> STEP re-import QA ->
STEP/DXF/STL exports -> tag-driven Gmsh mesh -> manifest -> hash-verified
downloads in the browser. The durable PostgreSQL API/worker publication path is
also covered by tests. It does not add FreeCAD and does not claim
general-purpose CAD.

## Implemented in this branch

- **Typed CAD contract**: schema `aeroforge.cad-request.v1` for two
  deterministic templates: `wedge-2d` and `mounting-bracket-3d`. Unknown
  fields, non-finite values, and out-of-range or inconsistent dimensions fail
  closed.
- **Parametric builders**: real CadQuery geometry for the 2-D verification
  wedge and a 3-D mounting bracket with through-holes and corner fillets. Each
  build returns expected dimensions and stable tag descriptors.
- **CAD adapter and QA** (`cad_adapter.py`): exports STEP, re-imports it through
  CadQuery/OpenCascade, and checks shape validity, bounds, area or volume, and
  one-to-one tag matching. It writes `geometry-qa.json` and a `faces.json`
  schema `aeroforge.geometry.v2` sidecar. Deterministic exports include STEP,
  DXF for the planar wedge, and STL for the 3-D bracket. The existing
  `build_step(outdir, theta_deg=...)` wedge entrypoint remains compatible for
  the external wedge pipeline.
- **Tag-driven Gmsh meshing** (`gmsh_adapter.py`, `mesh.py`): verifies the STEP
  hash and sidecar tags, maps mesher entities from recorded geometry
  descriptors instead of bounding-box guesses, and supports the 2-D wedge SU2
  mesh plus 3-D tetrahedral mesh quality/tag gates. The MSH 2.2 SU2 converter
  still accepts only first-order 2-D triangles.
- **Deterministic natural-language CAD intent** (`cad_intent.py`): parses
  supported prompts into the typed CAD request, records parsed text and
  defaults, and rejects unknown or ambiguous requests. It is not an LLM and
  never executes generated code.
- **CAD job engine** (`cad_runner.py`, `engines.py`, migration `004`): registers
  `cad-parametric` alongside `su2-wedge`. The runner builds CAD, runs STEP QA,
  runs tag-driven Gmsh meshing (wedge 2-D or bracket 3-D tetrahedra), and
  publishes all manifest-declared artifacts (STEP, DXF/STL, `faces.json`,
  `geometry-qa.json`, MSH, `mesh-gate.json`, and wedge SU2 mesh) through the
  durable job/worker contract.
- **Local API and browser UI**: the local harness accepts both `su2-wedge` and
  `cad-parametric` jobs. `POST /v1/cad/intent` exposes the deterministic prompt
  parser; the CAD Agent panel in the extended demo build has a CAD Job panel
  that parses prompts, submits typed jobs through the same-origin SSE transport,
  displays STEP QA and mesh gate results, and downloads artifacts with SHA-256
  verification. It calls no LLM and executes no model-written code.
- **CI coverage**: the `integration-contracts` job installs the Ubuntu GL/X11
  libraries needed to import CadQuery and Gmsh, verifies the imports, and runs
  the full Python integration suite including the new CAD contract, adapter,
  mesh, intent, and runner tests.

## Verified

- CadQuery 2.5.2 and Gmsh 4.13.1 imports were confirmed in this sandbox on
  2026-12-22 with the required shared libraries provided through
  `LD_LIBRARY_PATH` (no system packages were installed).
- Full Python integration suite: **188 tests passed** with a disposable
  PostgreSQL 16 instance and migration `004_cad_engine.sql` applied (re-run
  2026-12-22 after the SU2 calibration and smoke-verifier update). This
  includes real CadQuery geometry generation, STEP re-import QA, DXF/STL export
  checks, tag-driven Gmsh 2-D/3-D meshing, prompt parsing, local harness CAD
  jobs, `cad-parametric` runner publication, engine registry, worker, and
  API/store contracts.
- Durable PostgreSQL path: authenticated production API submit ->
  `DurableWorker` -> solver-pod-style subprocess running the real engine ->
  manifest publication -> artifact store -> API downloads for both `wedge-2d`
  and `mounting-bracket-3d`. A failed CAD build registers no artifacts.
- Frontend: full test suite passed (**519 tests passed, 4 skipped** on
  2026-12-22); `npm run typecheck` and `npm run lint` passed. Demo and production
  builds, production profile check, production bundle check, static header
  check, and staged-release checksums passed for `cad-studio-v2`.
- Production Playwright spec passed locally on 2026-12-22 (26.2 s) against the
  generated CSP headers: five-section navigation, CAD Studio prompt and
  localStorage sketch, geometry preview, export enablement, wedge verification
  exit criterion, inline worker with zero errors, and zero CSP/page errors.
  The demo worker-fallback spec also passed locally.
- Browser end-to-end check on 2026-12-22 (local API + Vite dev proxy + cloud
  browser): a typed wedge at 12 degrees, the default mounting bracket, and the
  prompt `make a 2D wedge with a 11 degree ramp` all produced succeeded jobs.
  The panel displayed `STEP QA passed` and `Mesh gate passed`. Downloading
  `wedge.step` reported `hash verified` and the artifact bytes matched the job
  manifest. The bracket job listed `part.step`, `part.stl`, `part.msh`,
  `faces.json`, `geometry-qa.json`, and `mesh-gate.json`.
- CAD Studio / Geometry / Export browser check on 2026-12-22 (production build
  and demo build): the prompt `rectangle 120 x 80 at 10, 20` created one
  rectangle (`applied 1 operation(s)`), persisted `aeroforge.cad.latestSketch.v1`,
  produced DXF/SVG/JSON downloads, and appeared in Geometry (`1 rectangle`,
  bounds X 10..130, Y 20..100 mm) and Export. A `make a 2D wedge with a 11 degree
  ramp` job succeeded (`STEP QA passed`, `Mesh gate passed`, 2733 nodes, min
  angle 39.6 deg); Geometry/Export loaded the manifest artifacts and the Export
  download of `wedge.step` completed after manifest SHA-256 verification.
- Cross-agent end-to-end check on real adapter output: the wedge produced
  `wedge.step`, `wedge.dxf`, `faces.json`, and `geometry-qa.json`, then Gmsh
  produced `wedge.msh` and `wedge.su2` with all four tags (361 nodes, 635
  triangles, minimum angle 43.8°). The bracket produced `part.step`,
  `part.stl`, `faces.json`, and `geometry-qa.json`, then Gmsh produced a 3-D
  tetrahedral `part.msh` with `base_bottom`, `base_top`, `outer_wall`, and
  `mounting_holes` face groups (1,500 elements, minimum minSICN 0.277).
- The legacy `build_step(outdir, theta_deg=...)` wedge entrypoint and the
  wedge component layout remain compatible with `run_wedge_pipeline.sh` and
  existing mesh tests.

## Update 2026-12-22 — CAD Studio, calibration, and release profile

- **Production profile expanded to `cad-studio-v2`**: Mission Control, Wedge
  Verification, CAD Studio, Geometry, and Export are now in the production
  build (`docs/adr-002-cad-studio-v2.md`). CAD Studio is an original browser
  sketch workspace with typed agent control, undo/redo, layers, snap, DXF/SVG/
  JSON import-export, and `window.aeroforgeCadStudio` host API. Geometry and
  Export panels are wired to real saved sketches and manifest-verified CAD job
  artifacts; they are no longer previews. External engine execution remains
  disabled in the static release, so CAD job downloads need a connected
  same-origin job service.
- **Unstructured su2 wedge calibrated**: the pipeline now uses an
  unstructured-specific config (MUSCL + Van Albada, CFL 2) and a calibrated
  extractor. The 0.04 m grid converged at residual `-8.02496` with beta error
  `+1.37%` and pressure-ratio error `+1.19%`; the 0.02 m grid converged at
  `-8.00198` with errors `+0.79%` and `+1.10%`. Topology, residual, and physics
  gates passed on both grids; the matrix remains blocked only on missing
  immutable runner identity. Evidence: `docs/unstructured-wedge-run-2026-12-22.md`.
- **OpenCADStudio research**: full findings and the integration decision are in
  `docs/cad-studio-research.md`. The GPL-3.0 web bundle is 104 MB zipped with a
  223 MB WASM file; it was not bundled. The original Studio borrows the useful
  command-bus and host-API pattern.
- **Same-origin job service wiring (2026-12-22):** the production API now
  exposes authenticated `POST /v1/cad/intent` with OIDC bearer, single-project
  `X-Project-ID`, engineer/admin role, and PostgreSQL project-membership checks
  plus audit events. The CAD Job, Geometry, and Export panels use a shared
  host adapter (`window.aeroforgeJobService`) in `src/lib/jobService.ts`; the
  production build fails closed and disables CAD job actions when no adapter is
  supplied, while the demo build keeps the local dev proxy. Deployment steps,
  proxy routing, and gates are in `docs/same-origin-job-service.md`.

## Pending or unverified

- The updated CI workflow has not been executed on GitHub Actions for this
  branch unless a run URL is recorded in the release notes. Its Ubuntu package
  list and workflow syntax were checked locally only.
- A real-cluster solver-pod run is still required (kind/cluster smoke); local
  tests exercise the durable API/worker and a solver-pod-style subprocess, not
  cluster scheduling, NetworkPolicy enforcement, or a deployed image digest.
- The unstructured wedge matrix requires a reviewed immutable runner identity
  and image digest before the overall matrix can report `PASSED`; do not invent
  those values.
- The natural-language parser is deterministic and covers the documented
template grammar only. CAD Studio prompt parsing is local-browser deterministic;
no LLM is called and no model-written code runs.
- A deployed OIDC identity provider, same-origin reverse proxy, and configured
  host adapter have not been exercised in this sandbox. The adapter and backend
  authorization are covered by unit and PostgreSQL API tests; a staging browser
  check must follow `docs/same-origin-job-service.md` before claiming external
  CAD jobs work in a deployed environment.
- OpenCADStudio is not included. Publishing a GPL-3.0 OpenCADStudio bundle would
  need a separate license and size decision.

## Deliberate boundaries

- Templates are deterministic and constrained; this is not arbitrary STEP
  import, free-form feature trees, assemblies, engineering drawings, GD&T, or
  tolerance analysis.
- STEP/DXF/STL are supported for the implemented templates. IGES, BREP, OBJ,
  glTF, OpenFOAM, VTK, and PDF remain unsupported.
- Gmsh is GPLv2+ with a linking exception; commercial distribution of a
  closed-source image needs licence review. CadQuery/OpenCascade and other
  dependency licences still require the existing counsel review.
- No physics validation, certification, or production deployment claim is
  added by this CAD vertical.

## Local checks

On Debian/Ubuntu, install the shared libraries before running CAD tests:

```bash
sudo apt-get install -y --no-install-recommends \
  libgl1 libglu1-mesa libopengl0 libxrender1 libxext6 libsm6 \
  libxft2 libfontconfig1
```

```bash
python -m unittest discover -s integration/tests -v
```

In a sandbox where libraries were extracted to a temporary directory, prefix
the command with `LD_LIBRARY_PATH=<extracted-lib-dir>`.
