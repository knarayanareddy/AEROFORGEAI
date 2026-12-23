# CAD editor parity plan — from CAD Studio to an OpenCADStudio-class editor

**Status date:** 2026-12-23
**Status:** Assessment and phased plan. The isolated Phase 1 bridge code and
its route tests exist, but they were tested against a fake OpenCADStudio server
only. The bridge panel and routes are kept out of the running app until a test
against a real OpenCADStudio binary passes; full parity is not delivered.
**Applies to:** `cad-studio-v2` static browser release, same-origin job service
(`docs/same-origin-job-service.md`), and a future CAM/FEA data path.
**Companion documents:** `docs/opencadstudio-plugin-integration.md` (single
sidecar bridge design), `docs/cad-kernel-options.md` (browser/Rust geometry
kernel options), `docs/cad-studio-research.md`, `docs/adr-002-cad-studio-v2.md`.

## Short answer

Full feature parity with OpenCADStudio is a multi-phase programme, not a single
change. OpenCADStudio is a mature Rust CAD application with DWG/DXF read and
write, a B-rep 3D kernel, layouts, plot styles, a command system, and desktop
plugins. AeroForge currently has a small browser 2D sketch workspace and two
constrained server CAD templates.

Two viable paths exist:

- **Path A — adopt OpenCADStudio as a separate editor sidecar.** AeroForge keeps
  its browser workspace and job path, and adds an authenticated same-origin
  bridge to an operator-run or hosted OpenCADStudio desktop instance. This is
  the fastest route to real DWG/DXF/STEP editing and 3D solid modelling without
  copying GPL code into AeroForge. Phase 1 wiring of this path is in progress in
  this change set.
- **Path B — build or embed an in-tree geometry kernel.** Use an OCCT
  WebAssembly worker in the browser, or extend the server CadQuery/OCCT feature
  service, or adopt a Rust kernel. This keeps editing inside AeroForge but takes
  far longer and needs a kernel licence and bundle-size decision.

**Copying OpenCADStudio source into AeroForge (Path C) needs a licence
decision first.** The AeroForge repository has no `LICENSE` file at its root
(confirmed 2026-12-23), which means default all-rights-reserved terms.
OpenCADStudio is GPL-3.0-or-later. Combining GPL-3.0 code into the distributed
AeroForge work would make that work subject to GPL-3.0 obligations. That may be
acceptable as a deliberate open-source decision, but it is not a technical
choice and needs owner and counsel review.

Recommendation: **adopt Path A now; add selective Path B capabilities later**
(for example, an in-browser 3D viewport and targeted solid features); do not
claim parity until the feature matrix below passes item by item.

## Current state and gap analysis

Current AeroForge capabilities (2026-12-23):

- **Browser 2D sketch workspace (CAD Studio):** lines, polylines, rectangles,
  circles, arcs, text, dimensions; layers, snap grid, pan/zoom, select and drag,
  undo/redo, measurement; JSON import/export, basic DXF export/import; SVG
  export; local autosave; typed JSON command dispatch, a short deterministic
  prompt parser, and `window.aeroforgeCadStudio`. Fully offline, no server.
- **Server CAD jobs:** `cad-parametric` engine with two fixed templates
  (`wedge-2d`, `mounting-bracket-3d`), built by pinned CadQuery 2.5.2/OCCT,
  STEP re-import QA, DXF/STL export, tag-driven Gmsh 4.13.1 meshing, and
  manifest hash verification. Browser preview and editable parameter restore
  were added on 2026-12-23.
- **Limits:** no 3D solid modelling in the browser, no B-rep editing, no DWG,
  no assemblies, no feature tree, no splines/hatches/blocks/xrefs/layouts/plot
  styles, no desktop plugins. Two templates only.

| Area | AeroForge now (2026-12-23) | OpenCADStudio (reference) | Target phase |
| --- | --- | --- | --- |
| 2D entities | Line, polyline, rectangle, circle, arc, text, dimension | Lines, polylines, curves, splines, hatches, text, dimensions, leaders, tolerances, tables | Phase 4–5 |
| Organisation | Layers, visibility, lock, undo/redo | Layers, blocks, external references, groups, selection sets | Phase 5 |
| Layout and plot | None | Model/paper space, viewports, plot styles (CTB/STB), PDF plot on desktop | Phase 5 |
| 3D solids | Two fixed CadQuery templates | Primitives, extrude, revolve, sweep, loft, booleans, ACIS tessellation, GPU viewports | Phase 3–4 |
| B-rep and QA | STEP re-import QA for two templates | Native B-rep kernel; STEP import and exact B-rep export | Phase 2–3 |
| Formats | DXF/SVG/JSON in browser; STEP/DXF/STL from jobs | DWG/DXF read/write, STEP AP203/214/242, STL, IFC, PDF, OBJ/SVG/LandXML; no IGES | Phase 2–5 |
| Automation | Typed JSON ops, short prompt grammar, one browser API | 700+ command names, scripts, headless `--serve`, REST, MCP, web control, LISP plugin | Phase 2–5 |
| Extensibility | No plugin API | Desktop native plugins (out-of-process `cdylib`, versioned API), plugin marketplace | Phase 5 or separate repo |
| UI/UX | One canvas panel, English | Desktop and web, GPU rendering, object snaps, tracking, 24 languages | Phase 5 |
| CAM/FEA hand-off | STEP/DXF/STL plus Gmsh mesh for two templates | Exact B-rep solids that downstream CAM/FEA can consume | Phase 3 |

Sources for the OpenCADStudio column: repository README, plugin architecture,
and automation docs (see Sources). No feature in the AeroForge column is claimed
beyond the code and docs in this repository.

## Options

| Option | What it is | Licence and size | Effort and time-to-parity | Security and ops | Decision |
| --- | --- | --- | --- | --- | --- |
| **A. OpenCADStudio sidecar via same-origin bridge** | AeroForge backend `/v1/cad/editor/*` proxies authenticated calls to a loopback OpenCADStudio REST/MCP endpoint; server holds the editor token; browser stays static | OpenCADStudio stays a separate GPL-3.0 program, not bundled; no AeroForge bundle growth | Low for open/edit/export of existing artifacts; medium for full workflow; fastest real editing path | Loopback only, server-held token, OIDC/RBAC/project gates, work-folder confinement, audit events; needs a running desktop/sidecar process | **Recommended first step** (Phase 1–3) |
| **B1. OCCT WebAssembly kernel in browser** | OpenCascade compiled to WASM (for example `opencascade.js`, `replicad`, `occt-wasm`) in a Web Worker; AeroForge owns document model and UI | OCCT is LGPL-2.1 with OCCT exception; roughly 4–10 MB compressed depending on build; see `docs/cad-kernel-options.md` | High; needs worker API, document model, feature tree, rendering, file IO, and tests | More browser compute and bundle weight; CSP worker rules; no server process needed | Later targeted slice (Phase 4) |
| **B2. Server CadQuery/OCCT feature service** | Extend `cad-parametric` beyond two templates with a generic typed feature tree executed server-side | Existing CadQuery/OCCT dependency chain; LGPL/OCCT exception review still needed | Medium-high; contract, validation, QA, and mesh work per feature | Fits existing worker/sandbox/auth gates | Useful for CAM/FEA-grade B-rep; Phase 3–4 |
| **B3. New Rust kernel (for example `truck`)** | In-house or embedded Rust kernel | Permissive licences exist, but STEP/boolean maturity varies | Very high; multi-year to approach parity | Needs Rust toolchain, WASM or native service | Not recommended now |
| **C. Fork or import OpenCADStudio code** | Copy the Rust workspace or web build into AeroForge | GPL-3.0 applies to combined work; repository has no licence file; web build ~104 MiB zip, ~304 MB unzipped, 223 MB WASM, takes over the page, no React embedding API | High; Rust/WASM build, UI rewrite, licence change, release size | Large trusted computing base; native plugins not available on web | Only after explicit GPL-3.0 relicense decision and counsel review |
| **D. Hybrid** | Sidecar editing now; in-browser kernel or server feature service for selected workflows later | Combination of A and B options | Incremental; parity grows with acceptance gates | Keeps fail-closed gates per feature | **Recommended target architecture** |

Detailed kernel size and licence research is in `docs/cad-kernel-options.md`.
Sidecar security and adapter details are in
`docs/opencadstudio-plugin-integration.md`.

## What this change set adds (Phase 1, in place)

- **Backend bridge (`/v1/cad/editor/*`):** authenticated routes reuse the
  existing OIDC bearer, single-project `X-Project-ID`, engineer/admin role, and
  project-membership gates. Routes cover readiness, open a manifest-verified
  artifact of a succeeded job, read session state, apply allowlisted edits
  (create allowed entity types, transform move, undo/redo), export to a new
  file with SHA-256, and close the session. The editor is disabled unless a
  loopback OpenCADStudio URL, server-held token, and work directory are
  configured (`AEROFORGE_ENABLE_CAD_EDITOR=false` forces it off). Implementation:
  `integration/aeroforge_integration/cad_editor_bridge.py` and the new routes in
  `production_api.py`; tests use a fake OpenCADStudio REST server, not a real
  binary.
- **Browser panel:** `src/lib/cadEditorService.ts` plus
  `src/components/cad/CADEditorPanel.tsx` call only relative `/v1/cad/editor`
  paths through the existing host adapter, fail closed when the service is not
  configured, and show readiness, session, edit, and export-hash results. The
  panel is mounted beside the CAD Job panel in the production and demo views.
- **Docs:** this plan, the kernel options companion document, and
  `docs/opencadstudio-plugin-integration.md`.

Not implemented and not verified in this change set:

- No OpenCADStudio binary, web build, or plugin is installed, bundled, or run.
- No real OpenCADStudio edit round-trip (open STEP/DXF, edit, export, hash
  compare) has been executed; the bridge tests use a fake REST server.
- No GPL legal review, no signed OpenCADStudio binary pin for a desktop release,
  no staging host, Kubernetes cluster, or identity provider was exercised.
- No CAM or FEA validation is added. STEP/STL/B-rep artifacts remain
  unvalidated for manufacturing or structural claims.
- The full parity matrix is not met. Only the Phase 1 wiring is targeted.

## Phased roadmap and exit gates

**Phase 1 — sidecar bridge and browser panel (this change set).**
Deliverables: `/v1/cad/editor/*` routes, bridge module, fake-REST tests,
`cadEditorService.ts`, `CADEditorPanel.tsx`, fail-closed UI, documentation.
Exit gates: auth/role/membership denial tests pass; loopback URL validation and
path-traversal tests pass; artifact staging verifies the manifest SHA-256;
export creates a new file and never overwrites the input; audit events cover
open/edit/export; frontend typecheck, lint, unit tests, and production build
pass; production release stays fail-closed without configuration.

**Phase 2 — staging against a pinned OpenCADStudio build and licence sign-off.**
Deliverables: exact OpenCADStudio release and SHA-256 for the desktop binary,
Windows/Linux sidecar runbook, licence review note, staging checklist results,
and `Edit in OpenCADStudio` smoke test on a succeeded `mounting-bracket-3d` STEP
and a `wedge-2d` DXF with back-converted output. Exit gates: counsel sign-off on
GPL boundary; operator handoff updated; real open/edit/export round-trip with
matching SHA-256; failure modes (editor down, token bad, work-folder escape)
fail closed and audited.

**Phase 3 — bidirectional CAD job loop.**
Deliverables: imported edited artifact recorded as a new immutable artifact
linked to its source job; new typed job contracts that accept a verified edited
STEP/DXF for QA/mesh; job manifest records source and derived artifact hashes;
Geometry and Export panels show the edited revision with provenance; CAM/FEA
hand-off contract (watertight solid checks, units, tolerance notes). Exit gates:
hash-linked lineage from source job to edited revision to mesh; Gmsh mesh gate
on derived solids; tests for tamper, missing manifest entry, and stale revision;
no overwrite of original job artifacts.

**Phase 4 — in-tree 3D modelling slice.**
Deliverables (depending on kernel decision): browser 3D viewport with GPU or
Canvas rendering, editable feature tree, at least extrude and one boolean
operation using OCCT WASM worker or the server feature service, STL/STEP export
with QA, undo/redo, and agent command schema. Exit gates: parity for the scoped
feature list; bundle size and licence notices checked; worker under CSP with
zero CSP errors; geometry tests and production Playwright spec pass; no
regression to the static offline CAD Studio.

**Phase 5 — parity hardening.**
Deliverables: remaining 2D drafting features (splines, hatches, blocks, external
references, layouts, plot styles), DWG read/write route (through the sidecar or
kernel), command and automation parity for the supported subset, performance
targets, security review, and internationalisation only if required. Exit
gates: each matrix row passes its own documented acceptance test and staging
evidence; external security review; operator handoff and release checklist
updated.

Each phase keeps external engine execution disabled by default and keeps the
production profile fail-closed.

## Testing requirements

- **Backend unit and route tests:** auth, role, membership, project-header
  mismatch, loopback URL rejection, allowlist rejection, staging hash
  verification, export path confinement, audit allow/deny events. Fake
  OpenCADStudio REST server on loopback; no real CAD engine required for Phase 1.
- **Frontend tests:** service unit tests for same-origin paths, auth headers,
  fail-closed resolution, response parsing; panel render tests for unavailable,
  enabled, session, edit, and export states; production Playwright test with a
  mocked `/v1/cad/editor/**` route and valid host adapter, plus the existing
  fail-closed test without an adapter.
- **Staging:** the Phase 2 checklist with a real pinned OpenCADStudio build,
  captured version and binary SHA-256, work-folder restrictions, and audit log
  excerpts.
- **Regression:** existing CAD vertical tests, browser sketch tests, job panel
  tests, production build checks, and CSP checks stay green.

## Decisions needed from the owner

1. **Licence:** keep AeroForge proprietary/all-rights-reserved and treat
   OpenCADStudio as a separate GPL-3.0 program behind the bridge, or deliberately
   relicense AeroForge (or a component) GPL-3.0 to allow code reuse. This blocks
   Path C and any code-level reuse; it does not block Path A/B.
2. **Deployment model for editing:** desktop sidecar on the engineer's machine,
   hosted sidecar next to the API, or pure-browser kernel. This sets the Phase 2
   and Phase 4 targets.
3. **Parity scope and order:** full OpenCADStudio parity, or first the CAM/FEA
   critical subset (robust B-rep solids, STEP/DXF/DWG exchange, booleans/fillets,
   watertight export to meshing). The subset route delivers usable CAM/FEA input
   sooner.
4. **Budget and timeline:** OpenCADStudio-class parity is a sustained programme
   with kernel work, CAD domain testing, and licence review. It should be
   planned as phases with gates, not one release.

## Sources

- AeroForge repository docs:
  [`docs/cad-vertical-status.md`](cad-vertical-status.md),
  [`docs/adr-002-cad-studio-v2.md`](adr-002-cad-studio-v2.md),
  [`docs/same-origin-job-service.md`](same-origin-job-service.md),
  [`docs/cad-studio-research.md`](cad-studio-research.md),
  [`docs/opencadstudio-plugin-integration.md`](opencadstudio-plugin-integration.md),
  [`docs/cad-kernel-options.md`](cad-kernel-options.md).
- OpenCADStudio README:
  https://github.com/HakanSeven12/OpenCADStudio
- OpenCADStudio plugin architecture:
  https://github.com/HakanSeven12/OpenCADStudio/blob/main/docs/plugin-architecture.md
- OpenCADStudio automation API:
  https://github.com/HakanSeven12/OpenCADStudio/blob/main/docs/automation/README.md
- OpenCADStudio v2026.52 release metadata (web bundle size and SHA-256 recorded
  in `docs/cad-studio-research.md`):
  https://github.com/HakanSeven12/OpenCADStudio/releases/tag/v2026.52
