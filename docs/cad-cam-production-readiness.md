# CAD/CAM Production Readiness Checklist

Date: 2026-12-24
Branch: `freebuff/production-readiness`

This checklist turns the two external reviews into bounded work packages. Each
package has a definition of done and a verification command. A package is done
only when its tests pass and the evidence is reported. Do not mark a package
done from source inspection alone.

## Release rule

The current production stack stays in place. The Rust engine and workbench are
references for behavior and safety rules. Do not copy the Rust web app or
replace the Python CAD/CAM worker in this change.

Machining output is always a plan that needs human review. No test or script in
this change authorizes a real machine run.

## Work packages

### 1. Fail-closed prompt parsing

Owner files: `integration/aeroforge_integration/cad_intent.py`,
`integration/tests/test_cad_intent.py`.

Done when:
- [x] Every issue traced in the Rust review gives either the exact requested
      part or a clear `ValueError`; it never builds a silently wrong part.
- [x] Flange count and metric thread forms parse correctly (for example
      `8 M10 holes on 110 mm bolt circle` gives 8 holes and an 11 mm clearance
      hole with a recorded assumption).
- [x] `150 mm OD` and the other documented dimension orders parse correctly.
- [x] Unsupported negations (`no 4mm holes`, `without holes`), unsupported
      shapes/modifiers (`L-shaped`, `counterbored`, `slot`, `chamfer`), edit
      directives (`remove hole 3`, `make the plate ...`), unknown material
      tokens, and leftover dimension-like tokens fail closed.
- [x] Existing supported prompts still parse, with explicit defaults/evidence.
- [x] Focused parser tests pass.

### 2. Safe deterministic CAM output (Python)

Owner files: `integration/aeroforge_integration/cam_adapter.py`,
`integration/aeroforge_integration/cad_contract.py`,
`integration/tests/test_cam_adapter.py`, related CAM tests.

Done when:
- [x] G-code sets tool length offset with `G43 H<n>` after each tool selection
      and cancels it with `G49` at the end.
- [x] G-code turns coolant on with `M8` after spindle start and off with `M9`
      before program end.
- [x] Tool changes retract to safe Z first; no tool change happens at cutting
      depth.
- [x] Through profiles get a workholding/tab strategy (or a clear fail-closed
      error if tabs cannot be placed); tabs are visible in the plan and G-code.
- [x] Material feeds/speeds are selected from an explicit material profile.
      Unknown material fails closed; an omitted material is an explicit recorded
      assumption, not an untracked default.
- [x] Drill operations use controlled pecking or an explicitly documented
      controller cycle; the plan names the controller dialect and warning.
- [x] Failed geometry/stock/machine checks block G-code output; warnings never
      silently produce a machinable release.
- [x] Focused CAM and contract tests pass.

### 3. Accurate production drawings

Owner files: `integration/aeroforge_integration/drawing_adapter.py`,
`integration/tests/test_drawing_adapter.py`.

Done when:
- [x] Overall dimensions use exact model/B-rep bounds, not tessellated
      projection bounds; a 150 mm flange dimension reads `150.00`.
- [x] Hole data includes positions (X/Y centre table or ordinate dimensions),
      diameter and count; flange drawings include the bolt-circle diameter
      (PCD) and centre marks.
- [x] Drawings state general tolerances and support per-dimension tolerance
      values without claiming certification.
- [x] Title block date is generated for the drawing run (with a test override)
      and is not a stale hard-coded date.
- [x] DXF output declares millimetre units and required layers.
- [x] Existing SVG/PDF/DXF/DWG gates still pass and focused drawing tests pass.

### 4. Browser CAM and studio safety

Owner files: `src/lib/camStudio.ts`, `src/lib/camStudio.test.ts`,
`src/lib/advancedCadCam.ts`, related frontend CAM tests. Touch
`src/components/cad/CADStudioPanel.tsx` only when the UI must expose a new
field.

Done when:
- [x] Browser G-code includes `G43 H<n>` after tool selection, `G49` at the end,
      coolant `M8`/`M9`, and safe retract before tool changes.
- [x] Material/feed/speed selection is explicit; unknown material fails closed
      and defaults are shown as assumptions.
- [x] Invalid/empty/out-of-stock plans cannot export G-code.
- [x] Existing browser CAM behavior and tests still pass; focused Vitest tests
      and TypeScript typecheck pass.

### 5. Solver pod work-volume isolation

Owner files: `integration/aeroforge_integration/solver_pod.py`,
`integration/aeroforge_integration/worker.py` (only if a per-job directory is
needed), `integration/tests/test_solver_pod.py`,
`integration/tests/test_smoke_solver_pod.py`, `scripts/smoke-solver-pod.py`.

Done when:
- [x] A solver Job mounts only its own job/attempt directory with Kubernetes
      `subPath`; it never mounts the shared PVC root.
- [x] The mounted sub-path is sanitized and checked to stay below the shared
      work root; sibling job directories are not reachable from the solver pod.
- [x] Worker and local executor paths still publish outputs and clean up.
- [x] Tests inspect the generated Job spec and assert the isolation rule; the
      solver pod tests pass.
- [x] A real Kubernetes smoke test is still required after CI/image access.

### 6. Production backup and restore drill

Owner files: `scripts/verify-production-backup-restore.sh`,
`integration/tests/test_production_backup_restore.py`,
`docs/production-backup-restore.md`.

Done when:
- [x] The script takes explicit source and scratch-target PostgreSQL DSNs from
      environment variables, refuses source == target, and refuses to overwrite
      a non-empty target unless the operator explicitly asks.
- [x] It creates a custom-format backup with restrictive permissions, restores
      into the scratch database, checks migration records and key table counts,
      and cleans temporary files on success and failure.
- [x] It never prints DSNs or passwords.
- [x] Automated tests cover success, unsafe target rejection, failed restore,
      and cleanup using local PostgreSQL or deterministic command shims.
- [x] A real restore drill against production-like infrastructure is still
      required and recorded separately.

## Verification commands

Run focused tests while working. Run the combined gate after all packages merge:

```sh
bash scripts/check-cad-cam-production-readiness.sh
```

Last source gate result (2026-12-24, rerun after the fresh-eyes review): 197
Python tests passed; 61 Vitest tests passed; TypeScript typecheck and browser
CAM lint passed. The gate does not run real DWG converters, real Kubernetes,
Docker, OIDC, or a CNC controller.

Fresh-eyes review fixes (2026-12-24):
- Browser G-code no longer emits duplicate `M9`/`M5` lines at tool changes or
  program end, and the unreachable GRBL multi-tool branch was removed.
- Invalid browser projects keep their specified material in the failed plan.
- The CAD-CAM Studio panel uses a two-column field grid so the material and
  post selectors are readable at desktop width. The default material option
  now reads `Not specified (aluminum 6061 assumed)`.
- The GRBL help text and empty G-code preview match the fail-closed behavior.
- Python G-code no longer repeats `M9`/`M5`/`G0 Z` at program end.
- Solver pod `subPath` checks use the same resolved paths as the execution
  check, including when the work mount path contains a symlink.

Browser check (2026-12-24, running app): the material selector, default
LinuxCNC post, GRBL fail-closed error, G-code preview, setup sheet, and
`aeroforge-cam.nc` download were checked in the CAD-CAM Studio panel. The panel
was viewed at 1440 px desktop width; other screen sizes were not viewed.

Follow-up limits still open inside the source scope:
- The parser handles new-part template requests only. Follow-up design edits and
  typed design history from the Rust workbench are not exposed in the production
  API yet.
- Drawing hole tables cover face-on holes in the top view. Side-facing hole
  tables need another pass.

## Not in this change

These gates need infrastructure, credentials, or an owner decision and cannot
be closed by source changes in this sandbox:

- Docker image build/run, kind/Calico cluster test, ingress/TLS, real IdP sign-in,
  real migration Job, real Prometheus scrape, and signed-image evidence.
- A dry run or real run on a supported CNC controller/machine by a qualified
  operator.
- Root repository `LICENSE` choice and written terms for CADAM/OpenSCAD/Gmsh/ODA
  use. Licensing is not legal advice.
- A billing/consent/audit path for sending CAD prompts or models to an external
  LLM provider.
- Parity gate for a future Rust service replacement; the Rust workbench stays a
  prototype for now.
