# AeroForge mock and scaffold inventory

**Reviewed:** 2026-12-13  
**Updated:** 2026-12-22 for the deterministic CAD backend vertical
**Purpose:** keep the current prototype honest while the external-engine path is built.

This inventory reconciles the repository with the production-integration plan in the
Google Drive review (`aeroforgeai-integration-and-production-plan.zip`). It is an
engineering status record, not a release claim. `SIMULATED`, `SCAFFOLD` and
`UNAVAILABLE` are valid states in the current offline cockpit; they must not be
read as evidence that an external engine, backend, standard or certification has
been exercised.

## Decisions

- **KEEP as the offline verification tier:** the browser Euler wedge solve and the
  tested analytical functions that feed it. A run is labelled `SOLVED` only after
  the solver actually completes; the comparison values are `DERIVED`.
- **KEEP as an explicitly labelled demo/offline tier:** the rest of the cockpit
  shell. These panels are useful for interaction design, but their fixture content
  is not production engineering evidence.
- **REPLACE behind the existing job/artifact contracts:** external CAD, meshing,
  SU2, FEA, retrieval and optimization. The local FastAPI service is a development
  harness only and must not be exposed as a production multi-user service.
- **DO NOT promote by renaming:** changing a fixture's label or adding a timer is
  not an implementation. A replacement needs an executable adapter, provenance,
  machine-checkable gates and a retained artifact or an explicit `UNAVAILABLE`
  result.

## Inventory

| Surface | Current state | Decision | Evidence needed to replace it |
| --- | --- | --- | --- |
| `src/components/dashboard/` | Runtime telemetry, saved designs and active jobs are `UNAVAILABLE`; no backend is connected. | **KEEP shell / REPLACE data source** | Authenticated session and design/job store with run IDs and artifact hashes. |
| `src/components/phase1/WedgeVerificationPanel.tsx` | Browser finite-volume Euler solve; exact wedge comparison; STEP/report/CEP export after a real run. | **KEEP offline tier** | Browser worker/fallback tests plus the existing physics and bundle tests. This is not SU2, RANS or certification analysis. |
| `src/components/cad/CADAgentPanel.tsx` | Demo wrapper: keeps the legacy derived KPI chain and local inlet regex parser below the real CAD Studio and CAD Job panels. `CADStudioPanel` is the browser-local 2D drafting workspace with typed JSON and deterministic prompt control, undo/redo, layers, and DXF/SVG/JSON export; it is now in the production profile `cad-studio-v2` together with the CAD Job panel. There is no LLM gateway or general B-rep CAD. | **KEEP demo wrapper / KEEP CAD Studio in production** | Add production job-service wiring and authorization before external engine execution; keep model-written code out of execution. |
| `src/components/cfd/CFDAgentPanel.tsx` | Derived inlet values mixed with local solver/residual/field fixtures. | **REPLACE field data** | A real job result from SU2 (or another approved solver), convergence gates, mesh/settings provenance and independently graded metrics. |
| `src/components/geometry/GeometryEnginePanel.tsx` | Real data view: renders the saved CAD Studio sketch entities, reads the latest manifest-published CAD job, fetches hash-verified QA/mesh/faces data, and shows an interactive STL wireframe preview when a connected job service provides `part.stl`. Shows honest empty states when no sketch or job exists. Included in production `cad-studio-v2`. | **KEEP real view** | Job-service data still requires a configured same-origin service; no certified B-rep editor is claimed. |
| `src/components/knowledge/KnowledgeGraphPanel.tsx` | Local examples; retrieval backend is unavailable and references are visibly unverified. | **REPLACE retrieval** | Licensed/indexed corpus, source/page citations and an explicit unanswered path. |
| `src/components/validation/ValidationEnginePanel.tsx` | Deterministic engineering heuristics; standards cards are `UNVERIFIED`. | **KEEP heuristic screen / REPLACE claims** | Controlled source, edition, clause, assumptions and independent review for every claimed requirement. No standards pass from this UI alone. |
| `src/components/optimization/OptimizationPanel.tsx` | Deterministic demo activity; no solver-backed optimizer. | **REPLACE evaluator** | Cached, resource-bounded `evaluate(inputHash, solverSettings, imageDigest)` and repeatable DOE/search evidence. |
| `src/components/export/ExportHandoffPanel.tsx` | Real export center: generates client-side DXF/SVG/JSON sketch downloads with SHA-256 notes, and lists/copies latest manifest-declared CAD job artifacts with SHA-256 verification when the same-origin job service is connected. No disabled preview-only actions; unsupported formats stay absent. Included in production `cad-studio-v2`. | **KEEP real export center** | CAD job artifact downloads require the connected job service; sketch exports are not certified B-rep geometry. |
| `src/data/aeroforgeSimulationData.ts` | Intentionally labelled demo fixtures used by legacy panels. | **REPLACE or retain only offline** | Real service responses with provenance. No fixture may be presented as solver output. |
| `integration/aeroforge_integration/` | CadQuery/Gmsh/SU2 wedge pipeline, FastAPI/SQLite job harness, and deterministic CAD backend (typed CAD request, CadQuery templates, STEP re-import QA, DXF/STL exports, tag-driven Gmsh 2-D/3-D meshing, prompt-to-request parser, and `cad-parametric` durable engine) with contract tests. Unstructured SU2 wedge is calibrated and passes topology, residual, and physics gates on 0.04 m and 0.02 m grids (matrix still needs reviewed runner identity). Local CAD jobs run end to end; production CAD Studio is browser-local and the CAD Job panel requires a connected same-origin service. | **KEEP as local/scaffold; promote job service only after gates** | Run a real-cluster solver-pod smoke test; complete identity, authorization, worker isolation, licensing, retention, and deployment gates before external engine execution in production. |
| `integration/container/Dockerfile` | Fixed Python/SU2/package versions and required GL libraries; base image and OS package digest are not immutable in the repository. | **REPLACE deployment pin** | Registry image digest, OS inventory/SBOM, non-root/no-network worker configuration and captured command/runtime identity. |
| `policy/export_control.rego` and `src/lib/exportPolicy.ts` | Conformance-tested demonstration rules with invented thresholds and an adjacent legal disclaimer. | **KEEP as test fixture only** | Counsel-supplied rules evaluated by the authoritative server-side policy service. Never use the browser verdict for an export decision. |
| `deploy/k8s/` and `deploy/slurm/` | Deployment/submission scaffolds; no cluster execution evidence. | **KEEP as scaffold** | One measured real run per supported target, including resource use, cancellation, failure retention and runbook evidence. |

## Controls already present

- The routed panel provenance map in `src/App.tsx` is exhaustive over `AppSection`.
- `ProvenanceChip` labels `DERIVED`, `SOLVED`, `SIMULATED`, `SCAFFOLD`,
  `EVALUATED`, `MIXED SOURCES` and `UNAVAILABLE` at the point of use.
- The browser worker is inlineable and has a tested asynchronous fallback; the
  fallback and cancellation path must remain status-visible.
- Synthetic SU2 fixtures and the external integration report retain
  `NOT_RUN`/`SYNTHETIC` boundaries rather than claiming physical validation.
- CEP manifests include limitations and the export-control warning; bundle and
  signature tests fail closed on mutation or malformed evidence.
- Node and Python dependencies are lock-pinned and audited in CI. Lock pins do
  not by themselves establish a reproducible native-engine image digest.

## Next proof gates

1. Run the deterministic CAD backend and CadQuery → Gmsh → SU2 chain in a pinned
   Linux/CI runner with a reviewed image digest and runner identity, then run the
   staging-cluster smoke test and keep raw inputs, logs, restart fields, mesh,
   history and image identity together. The calibrated unstructured wedge passes
   topology, residual, and physics gates on 0.04 m and 0.02 m grids locally
   (`docs/unstructured-wedge-run-2026-12-22.md`), but the matrix overall remains
   blocked on missing immutable runner identity.
2. Run the production solver-pod smoke on a real cluster (kind or staging) and
   attach its output; no cluster execution has been recorded yet.
3. Add the calibrated real-run fixture to CI grading and keep the full external
   run in an opt-in/nightly job if it is too expensive for every pull request.
4. Decide whether structural analysis and fabrication export are in scope before
   adding CalculiX/FEniCSx or an AGPL slicer. Do not add those engines merely
   because they appear in the review catalogue.
5. Replace the local single-user harness only after a deployment decision covers
   identity, tenant authorization, durable jobs, object storage, sandboxing,
   signing-key management, retention and recovery.

Until these gates are closed, the repository is a verified offline prototype plus
an unproven external-integration scaffold. That is the intended status.
