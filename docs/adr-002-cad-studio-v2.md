# ADR-002: CAD Studio / wedge release (`cad-studio-v2`)

**Status:** Accepted for the next static browser release
**Date:** 2026-12-22
**Scope identifier:** `cad-studio-v2`
**Later extension:** `docs/adr-003-advanced-cad-cam.md` records the 2026-12-23
advanced CAD, drawing, and CAM additions; the limits below describe the
original static `cad-studio-v2` release scope.

## Decision

The production browser profile now includes:

- **Mission Control** — release overview and navigation.
- **Wedge Verification** — the deterministic browser Euler wedge solve and exact
  oblique-shock comparison from `validated-wedge-euler-v1`, unchanged.
- **CAD Studio** — an original browser-local 2D drafting workspace with typed
  document schema `aeroforge.cad-sketch.v1`, undo/redo, layers, snap, pan/zoom,
  measurement, deterministic prompt and JSON command control, and DXF, SVG, and
  JSON export/import. It exposes a host automation API
  (`window.aeroforgeCadStudio`) for agents, LLMs, and browser automation.
- **Geometry** — real views of the saved CAD Studio sketch and any
  manifest-verified CAD job geometry, QA, mesh, and STL data when a same-origin
  job service is connected.
- **Export** — working client-side sketch downloads plus manifest hash-verified
  CAD job artifact downloads when the job service is connected.

The release remains a static single-file browser build. CAD Studio works fully
offline. External CAD job execution is **not** bundled into the static release;
the CAD job panel only succeeds when a configured same-origin `/v1` job service
is connected. External engine execution is therefore recorded as `false` in
`config/production-scope.json` until a separately deployed, reviewed service is
available.

## Why OpenCADStudio is not bundled

OpenCADStudio was evaluated in depth (`docs/cad-studio-research.md`). Its web
build has strong command automation, but at v2026.52 it is a 104 MB zip with a
223 MB WASM binary, is licensed GPL-3.0-or-later, has no published embedding API
for mounting inside an existing React app (host control is through the whole
window), and has no certification or production support. Bundling it would add
a large third-party runtime and copyleft obligations to this release.

AeroForge therefore uses an original, smaller browser sketch workspace that
borrows the useful command-bus and host-API pattern. OpenCADStudio can still be
used later as an optional self-hosted sidecar or external workspace under a
reviewed license decision.

## Explicitly not in this release

- General-purpose B-rep CAD, assemblies, tolerances/GD&T, or 3-D CAM. An
  independent browser-local 2.5-D CAM planner (stock, tools, facing/profile/
  pocket/drill planning, toolpath preview, coverage simulation, setup sheet,
  and G-code export) is included with CAD Studio; its output is a starting
  plan and is not machine-validated or certified.
- Browser-local DWG, IGES, BREP, OBJ, VTK, OpenFOAM, or PDF editing/export.
  (Server drawings support DWG only through a configured licensed external
  converter; see `docs/dwg-export.md`.)
- External CadQuery/Gmsh/SU2 job execution in the static browser release.
- FEA, physics validation, certification, or export-control compliance claims.
- Multi-user drawing storage, identity, tenant isolation, or persistent server
  sessions for the browser sketch workspace.

## Promotion gates for external engine execution

The earlier `cad-cfd-v2` gates in ADR-001 still apply before any external CAD or
CFD engine is promoted into a hosted production profile: immutable runner image
with SBOM/provenance, reviewed worker sandbox, durable identity/tenant
authorization and storage, calibrated two-grid evidence with runtime identity,
and a production UI gate. The browser-side wiring path for a separately
deployed same-origin CadQuery/Gmsh service is documented in
`docs/same-origin-job-service.md`: an authenticated `/v1/cad/intent` route, a
fail-closed host OIDC adapter (`window.aeroforgeJobService`), authenticated
artifact downloads, and same-origin proxy/isolation gates. The static
`externalEngineExecution` flag stays false; the host adapter enables a connected
service only after the deployment gates are recorded. The calibrated unstructured wedge evidence in
`docs/unstructured-wedge-run-2026-12-22.md` covers the physics/extraction gate
for the M=5.5, theta=10 deg wedge but does not replace the deployment and
security gates.
