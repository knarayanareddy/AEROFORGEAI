# AeroForge AI

AeroForge is a React/TypeScript engineering cockpit with a tested analytical core, a deterministic in-browser 2-D Euler wedge benchmark, and a browser-local CAD Studio workspace with typed agent control. The current production profile is `cad-studio-v2`: it exposes Mission Control, Wedge Verification, CAD Studio, Geometry, and Export. It is **not** a hosted external CAD/CFD platform, a certified CAD kernel, a certification tool, or a multi-tenant service.

The extended demo build keeps additional panels and the local integration harness, durable-service contracts, and deployment manifests as scaffolds for operator review; none are production, compliance, or physics-validation evidence by themselves. Read [`docs/adr-002-cad-studio-v2.md`](docs/adr-002-cad-studio-v2.md) for the current release decision, [`docs/cad-studio-research.md`](docs/cad-studio-research.md) for the OpenCADStudio research, and [`docs/production-operator-handoff.md`](docs/production-operator-handoff.md) for the blocked last-mile gates. The original wedge-only decision is [`docs/adr-001-initial-production-scope.md`](docs/adr-001-initial-production-scope.md).

## Capability status

| Area | Current status | Boundary |
| --- | --- | --- |
| Wedge benchmark | Browser finite-volume Euler solve, exact oblique-shock comparison, deterministic tests, cancellation and hash-manifested local downloads | A reproducible browser software result is not an external solver record, measurement, certification, or production CFD evidence |
| External CFD / CAD / FEA | External engine execution is disabled in the static production release. Immutable-runner, provenance, evidence, API interfaces, a server-side engine registry, and a manifest-driven artifact contract exist as fail-closed foundations. The constrained CAD backend (CadQuery/OpenCascade + Gmsh) supports `wedge-2d`, `mounting-bracket-3d`, `flange-3d`, `general-3d`, `step-import-3d`, and `assembly-3d` with STEP re-import QA, stable tags, STEP/DXF/STL exports, tag-driven Gmsh meshing, engineering drawing sheets (`drawing.svg`, `drawing.dxf` with native dimensions, `drawing.pdf`, `drawing.json`, A0–A4 sheets, paper-space layout, and custom title-block metadata, and optional `drawing.dwg` through an operator-installed ODA File Converter, GNU LibreDWG, or OpenCADStudio, with real OpenCADStudio and ODA round trips verified, and real LibreDWG conversion verified), deterministic 2.5-D milling plus turning, heightfield surface finishing, indexed 4-axis/5-axis drilling, and linear 5-axis contouring CAM, declarative machine-limit validation, G-code export, and hash-verified downloads. CAD Studio in production is a browser-local 2D sketch workspace with typed JSON/prompt control, a deterministic 2.5-D CAD-CAM studio (stock, tools, facing/profile/pocket/drill operations, toolpath preview, stock-removal coverage simulation, setup sheet, post presets, and G-code export), and a local 3-D OpenSCAD modeller using the vendored CADAM/OpenSCAD WASM; the Geometry panel has an interactive shaded STL viewer with Solidcraft render-catalog excerpts. The CAD Job panel works only when a same-origin job service is connected. Asset sources, hashes, notices, and the owner's permission record are in [`docs/asset-provenance.md`](docs/asset-provenance.md). See [`docs/cad-vertical-status.md`](docs/cad-vertical-status.md), [`docs/cam-initial-feature.md`](docs/cam-initial-feature.md), [`docs/dwg-export.md`](docs/dwg-export.md), [`docs/adr-003-advanced-cad-cam.md`](docs/adr-003-advanced-cad-cam.md), [`docs/cadam-research-and-parity.md`](docs/cadam-research-and-parity.md), and [`docs/unstructured-wedge-run-2026-12-22.md`](docs/unstructured-wedge-run-2026-12-22.md) | Registered durable engines are `su2-wedge` and `cad-parametric`; the calibrated unstructured wedge passes topology, residual, and physics gates on 0.04 m and 0.02 m grids, but the matrix needs reviewed runner identity. General CAD is an explicit JSON feature language with box/cylinder/sphere/cone/torus/extrude/revolve/sweep/loft, hole, fillet/chamfer/shell, mirror, linear/circular patterns, booleans, and transforms; STEP import/export uses a metre-declared STEP and redacts uploaded base64 from published metadata and manifests; assembly-3d supports coincident, distance, and angle mates between named components. It is not arbitrary scripted CAD, a visual associative sketch-to-solid modeler, or a browser B-rep kernel. CAM output is a deterministic starting plan; contour_5_axis uses linear A/C interpolation, and machine validation checks declared limits only. It is not collision simulation, kinematic certification, or machine certification. DWG requires a configured external converter (ODA, OpenCADStudio, or GNU LibreDWG) and fails closed when none is available; no converter is bundled. The OpenCADStudio and ODA File Converter DXF-to-DWG-to-DXF round trips are verified; GNU LibreDWG conversion is verified with a readback limitation on rotated vertical dimensions. Arbitrary B-rep surface machining, FEA, RANS, structural, or measured results are not claimed |
| Geometry / export | Production CAD Studio exports DXF, SVG, and JSON locally from the saved browser sketch. Geometry and Export panels show the real sketch and manifest-verified CAD job artifacts (STEP, DXF/STL, MSH, QA, CAM plan, G-code, and 3-D drawing SVG/DXF/PDF/JSON) when a same-origin job service is connected; wedge downloads remain `wedge.step`, `report.md`, and `cep.bundle.zip` | No browser-local DWG or IGES/BREP/OBJ/VTK/OpenFOAM writing or PDF editing, certified general B-rep kernel, fully associative dimensions, or GD&T exists; browser DXF import converts units to mm and LWPOLYLINE plus old-style POLYLINE/VERTEX bulges to arcs; server STEP import normalizes declared mm/metre/inch units to metres and drawings support DWG only through a configured external converter |
| Durable service | PostgreSQL schema/repository (migrations through 004), content-addressed store contract and S3 adapter, OpenAPI, OIDC/RBAC, durable route layer, worker loop with isolated solver Job executor, deterministic CAD engine, and manifest-driven artifact publication | `production_app.py` mounts the durable OIDC job API only with `AEROFORGE_ENABLE_PRODUCTION_API=true` and complete production configuration; otherwise it stays fail-closed. The worker still needs `AEROFORGE_ENABLE_WORKER=true`. A real-cluster smoke run is still required. Registered engines: `su2-wedge` and `cad-parametric` |
| Compliance / policy | Deterministic policy, audit, signature, and readiness checks are available for development | Thresholds and labels are illustrative; there is no legal, export-control, standards, or security certification |
| Knowledge / optimization / LLM | Demo-only panels are excluded from the production build | No connected graph/retrieval service, optimizer, Ollama, or remote LLM gateway |
| Deployment | Production build scope check, image-lock/SBOM/scan contract, evidence matrix, production web image and same-origin gateway definitions, migration Job, TLS Ingress, and hardened Kubernetes overlay | No immutable runner, registry, cluster, Slurm host, object store, identity provider, or production deployment is available in this sandbox; the web image, OIDC sign-in, ingress, migration Job, and solver cluster path are unverified until run on staging |

The durable integration boundary uses a server-side engine registry (`integration/aeroforge_integration/engines.py`): jobs use the envelope `{engine, request}`, and unknown engines fail closed before storage. The artifact contract (`artifact_contract.py`) requires `manifest.json` schema `aeroforge.run-bundle.v2` with a `published_artifacts` list; every descriptor must declare `bytes` and `sha256`, or a `checksum_sidecar`. The worker validates declared names, media types, sizes, hashes, paths, symlinks, and sidecar digests before publishing only `manifest.json`, declared artifacts, and any named checksum sidecar companion. Unlisted files are never published. Current registered engines: `su2-wedge` and `cad-parametric` (deterministic constrained CAD artifacts).

**Provenance labels:** `DERIVED` means computed from tested relations; `SOLVED` means produced by the browser benchmark solver or an actually executed tool, without implying validation; `EVALUATED` means deterministic software rules ran, without implying their authority; `SIMULATED` means fixtures/timers; `SCAFFOLD` means prepared for an external engine but not executed by it; `UNAVAILABLE` means no defensible value exists yet; `MIXED SOURCES` indicates a panel combines categories. A valid case file is not a solver run, and convergence alone is not validation.

Export-control thresholds shown in the demonstration are invented placeholders. **ILLUSTRATIVE POLICY — NOT LEGAL ADVICE.** Do not use the preview verdicts for export decisions.

## Quickstart

Requirements: Node.js 20.19+ or 22.12+ (Node 22 LTS recommended).

```bash
npm ci
npm run dev
```

The dev and preview servers bind to `127.0.0.1` by default and only accept
loopback Host headers. To use a tunnel or custom hostname, set a comma-separated
allowlist such as `VITE_ALLOWED_HOSTS=tunnel.example.com` in `.env.local` or the
environment.

Production-scope build and preview:

```bash
npm run build:production
npm run preview
```

`npm run build` retains the extended demo profile for local review; it is not the
production release artifact. `npm run build:production` selects the separate
production entrypoint, bundles only the five allowed sections, and fails if the
built HTML contains demo/scaffold panels or unsupported capability labels. The
browser worker remains inline and the demo-profile CI browser test exercises both
normal execution and fallback when a worker fails.

## Static release (`cad-studio-v2`)

The current release is a static single-file browser app covering Mission
Control, Wedge Verification, CAD Studio, Geometry, and Export. CAD Studio
sketching, deterministic prompt/JSON agent control, and DXF/SVG/JSON exports
run locally in the browser. The static release has no backend, accounts, server
data storage, or external engine execution; CAD job artifact downloads require a
connected same-origin job service. Read
[`docs/adr-002-cad-studio-v2.md`](docs/adr-002-cad-studio-v2.md) for the full
boundary. A deployed host can connect the CAD Job, Geometry, and Export panels
through the built-in `/job-service-config.json` OIDC/PKCE config or a host
adapter and the same-origin `/v1` route documented in
[`docs/same-origin-job-service.md`](docs/same-origin-job-service.md); without
that wiring the production panels fail closed.

For the durable service, `deploy/production/` supplies a production web image
that serves the app, the pinned OpenCADStudio web build, `/job-service-config.json`,
and same-origin `/v1`, `/health`, and `/oidc` proxies through one HTTPS origin.
`deploy/k8s/production/` adds the web Deployment/Service, TLS Ingress,
migration Job, web ConfigMap, and web NetworkPolicies. Operator inputs (image
digests, Secrets, JWKS, OIDC provider, reviewed CIDRs, project rows) and the
staging verification checklist are in
[`deploy/production/README.md`](deploy/production/README.md) and
[`deploy/k8s/production/README.md`](deploy/k8s/production/README.md). These
definitions were not built or deployed in this sandbox.

Stage the release artifact and checksums:

```bash
npm run release:stage
(cd release/cad-studio-v2 && sha256sum -c SHA256SUMS)
```

`release/cad-studio-v2/` contains `index.html`, the generated `_headers` and
`vercel.json` security headers (including the build-specific CSP hashes), and
`SHA256SUMS`. Host the folder on a static host over HTTPS that applies `_headers`
(Netlify, Cloudflare Pages) or `vercel.json` (Vercel). The CSP hashes belong to
the exact `index.html`; rebuild and restage after a change. Follow
[`docs/release-checklist.md`](docs/release-checklist.md) before tagging or
publishing. A public release still needs the owner to choose and add the root `LICENSE` file; third-party notices and the recorded CADAM/OpenCADStudio permission are in [`docs/asset-provenance.md`](docs/asset-provenance.md).

## Quality checks

```bash
npm run typecheck
npm run lint
npm test             # default suite; excludes the slower golden solve tests
npm run test:golden  # wedge solver against analytic theory
npm run test:inlet   # inlet ramp-shock checks
npm run test:all     # includes the golden tests
npm run test:e2e     # Playwright against the production build (Chromium required)
npm audit --audit-level=high
```

Optional Python integration-contract checks (Python 3.11). On Debian/Ubuntu
install the GL/X11 libraries for CadQuery/Gmsh first: `libgl1 libglu1-mesa
libopengl0 libxrender1 libxext6 libsm6 libxft2 libfontconfig1`.

```bash
python3 -m venv .venv
.venv/bin/pip install -r integration/requirements.lock
.venv/bin/pip install --no-deps --no-build-isolation -e integration
.venv/bin/python -m unittest discover -s integration/tests -v
.venv/bin/pip-audit -r integration/requirements.lock
```

CI runs typechecking, lint, the default tests, both build profiles, dependency audits for the Node and Python locks, browser worker/fallback tests, physics goldens, CEP bundle verification, SU2 input/schema and synthetic-parser checks, integration contract tests, and policy/signature/Kubernetes checks. Synthetic SU2 fixtures are explicitly labeled and are not treated as evidence of a real run. The integration job installs Ubuntu GL/X11 libraries and runs real CadQuery/Gmsh CAD contract and mesh tests; the full SU2 solver image/run remains a separate gated gate, not a physics-validation claim.

Production promotion is intentionally fail-closed until an operator supplies the immutable image lock, signed provenance, SBOM, vulnerability scan, Kubernetes substitutions, approved KMS/HSM reference, tenant identity/storage configuration, a real-cluster solver-pod smoke run, and a real two-grid calibrated evidence matrix. Local checks report those missing inputs as `INCOMPLETE` rather than silently passing. The production web image and OIDC/ingress/migration path additionally require a real image build, staging deployment, browser sign-in, and real CAD job before they can be called end-to-end verified.

## Repository map

- `src/lib/` — physics, Euler solver, case writers, result parsing, CEP and policy logic.
- `src/workers/` and `src/hooks/` — worker transport and wedge solve orchestration.
- `src/components/` — cockpit panels; the per-panel provenance registry is in `src/App.tsx`.
- `oracle/`, `policy/`, `scripts/`, `deploy/` — independent checks and external-engine/deployment scaffolding.
- `docs/phase-*.md` — phase evidence and limitations.
- `docs/mock-inventory.md` and `docs/license-and-runtime-matrix.md` — current demo/scaffold inventory and external-runtime boundaries.
- `docs/execution-plan-from-review.md` — prioritized next work. The wedge benchmark is complete; inlet higher-order convergence and physics grading are the next external-engine gates.
