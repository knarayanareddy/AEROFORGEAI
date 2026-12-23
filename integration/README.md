# External CAD, mesh, and wedge integration (local harness)

This provides an executable **CadQuery → Gmsh → SU2** path for the simple 2-D verification wedge, a deterministic **CAD backend** for `wedge-2d`, `mounting-bracket-3d`, `flange-3d`, `general-3d`, `step-import-3d`, and `assembly-3d`, engineering drawing generation, mesh/geometry quality gates, deterministic CAM/G-code, residual summaries, hash manifests, a ZIP handoff, and an opt-in local FastAPI job API. See [`docs/cad-vertical-status.md`](../docs/cad-vertical-status.md) and [`docs/adr-003-advanced-cad-cam.md`](../docs/adr-003-advanced-cad-cam.md) for the scope and boundaries. It is integration code; it is **not evidence of production deployment or physics validation**.

## Status / evidence boundaries

- CadQuery is required at **2.5.2** and Gmsh at **4.13.1**. The code rejects other versions. `requirements.lock` pins the resolved Python dependency set; the container Dockerfile pins direct Python dependencies and uses a fixed Python base tag. **The OS image and built OCI digest are not yet immutably pinned**—capture the final image digest and package inventory before calling a run reproducible.
- The deterministic CAD adapter validates a typed request, builds real CadQuery/OpenCascade geometry, exports STEP, re-imports the STEP through the kernel, and checks validity, bounds, area/volume, and one-to-one tag matching. It writes `geometry-qa.json` and a `faces.json` schema `aeroforge.geometry.v2` sidecar with stable tag descriptors and hash-checked STEP/DXF/STL export metadata. The legacy `build_step(outdir, theta_deg=...)` wedge entrypoint remains compatible.
- The deterministic CAD adapter also supports `general-3d` (validated JSON feature tree with box, cylinder, sphere, cone, extrude, revolve, sweep, and loft base features; mirror; linear and circular patterns; translate/rotate; fillet, chamfer, and shell; and boolean operations), `step-import-3d` (base64 STEP upload with a 2,000,000-byte limit and ISO-10303-21 header check), and `assembly-3d` (2–12 named components with an optional assembly name, combined into a multi-solid compound). Assembly metadata records the assembly name, overall bounds and solid count, and each component's translation, rotation, solid count, and bounds. Multi-solid STEP QA checks the expected solid count; faces are tagged `body`.
- The drawing adapter (`drawing_adapter.py`) imports each 3-D job's STEP and projects real OpenCASCADE hidden-line views (front, top, right, isometric) onto an A3 or A4 landscape sheet with a border and title block. An optional request `drawing` object sets the title, drawing number, revision, material, and sheet size. It writes `drawing.svg`, `drawing.dxf` (R2018 with layers and native ezdxf dimensions), `drawing.pdf`, and `drawing.json`. When a licensed external converter is configured through `AEROFORGE_DWG_CONVERTER` (ODA File Converter, GNU LibreDWG, or a custom converter path/callable), it also writes `drawing.dwg`, records it in `drawing.json` and the manifest (`dwg_supported: true`), and the runner publishes it. With no converter configured, the manifest records `dwg_supported: false` and no `drawing.dwg` is created; a configured converter that is missing or fails makes the job fail closed. No converter is bundled; ODA File Converter has commercial licence terms and LibreDWG is GPLv3+. See [`docs/dwg-export.md`](../docs/dwg-export.md).
- The independent CAM adapter (`cam_adapter.py` and `cam_advanced.py`) uses pure Python and no external CAM service or OpenCADStudio dependency. The fixed templates generate deterministic 2.5-D toolpaths (`wedge.gcode`/`part.gcode`/`flange.gcode` plus `cam-plan.json`). The general/STEP-import/assembly templates require explicit `cam.process` (`turning`, `surface_3d`, `indexed_4_axis`, or `indexed_5_axis`), `cam.process_parameters`, and a `cam.machine` profile; indexed 5-axis is A/C rotary indexing, not simultaneous contouring; machine-limit validation checks the rendered G-code. Optional machine profiles also validate fixed-template G-code. These are deterministic starting plans, not collision simulation, machine certification, or physical validation; details and limits are in [`docs/cam-initial-feature.md`](../docs/cam-initial-feature.md).
- Gmsh verifies the STEP hash and sidecar tags, maps mesher entities from recorded geometry descriptors instead of bounding-box extents, and supports 2-D planar meshing plus 3-D tetrahedral mesh/tag/quality gates, including multi-volume compounds. The MSH 2.2 ASCII SU2 converter still accepts only first-order 2-D triangles and line boundary groups. It checks marker presence, finite planar coordinates, connectivity, non-degenerate cells, a 5° minimum-angle floor, and minimum area. That is only a **basic mesh screen**, not boundary-layer adequacy or mesh independence.
- The natural-language CAD intent parser (`cad_intent.py`) is deterministic, schema-validated, and record-building; it is not an LLM and never executes generated code. The durable registry adds `cad-parametric` alongside `su2-wedge` with a manifest-publishing CAD runner that also runs tag-driven Gmsh meshing and deterministic CAM/G-code export. The local harness exposes the parser at `POST /v1/cad/intent` and accepts both engines; the demo CAD Agent panel submits typed or parsed requests through the same-origin SSE transport and shows QA/mesh/CAM gates plus hash-verified downloads.
- The SU2 runner rejects a binary that does not identify as v8.6.0 and uses the repository's wedge configuration with the generated unstructured mesh. Post-processing reads the actual history and restart CSV: it summarizes residual trend and derives nodal density, pressure, speed, and Mach from conservative fields. These diagnostics are separate from physics validation. A fail-closed unstructured extractor (`aeroforge_integration/unstructured.py`) maps restart fields by PointID and actual coordinates, interpolates across real triangles, and detects a single shock jump. It is **not calibrated against a real unstructured SU2 wedge result**, so it emits diagnostics with `physics_verification: NOT_RUN` even if SU2 exits 0 or meets a residual threshold. The pipeline now invokes it (`aeroforge_integration/pipeline_diagnostics.py`) after SU2: restart↔mesh topology is a hard gate (coordinate match; on mismatch the pipeline writes `topology-summary.json` and exits 3 with no bundle), and the extractor's `NOT_RUN` record is attached to the bundle via `verification.json`.
- The archive manifest (`schema: aeroforge.run-bundle.v2`) records the engine ID/version, `published_artifacts` descriptors, exact files' SHA-256, tool identity, case inputs, mesh/residual gates, and explicit verification status. Every published-artifact descriptor must declare `bytes` and `sha256`, or a `checksum_sidecar`. The worker publishes only `manifest.json`, declared artifacts, and any named checksum sidecar companion after validating paths, symlinks, hashes/sizes, and sidecar digests. `api-runner.log` stays a local operator log and is not published. Mutations between manifest generation and ZIP writing fail closed.
- Local checks can exercise MSH conversion, provenance packaging, residual summaries, and API authentication/validation without CAD/Gmsh/SU2. Run the integration contract suite with `python -m unittest discover -s integration/tests -v`.

## Run the actual external pipeline

This requires Linux shared libraries for OpenCascade/Gmsh (including GL libraries), the locked Python dependencies, and an **identified SU2_CFD 8.6.0 executable**. Do not substitute a solver or version silently.

```bash
python3 -m venv .venv
.venv/bin/pip install -r integration/requirements.lock
.venv/bin/pip install -e integration --no-deps
SU2_BIN=/absolute/path/to/SU2_CFD \
  integration/run_wedge_pipeline.sh --workdir build/integration-wedge
```

The pipeline keeps raw inputs and logs in its work directory and emits `aeroforge-run.zip`. `solver.json` records the solver's actual exit code (written even when the solver fails, before the fail-closed exit). It stops if CadQuery, Gmsh, SU2, expected outputs, the density-residual history gate, or the restart/mesh topology gate is malformed. **It intentionally does not issue an inlet/wedge physics PASS for an unstructured mesh.** A successful process exit is not validation. The runner expects the executable's `--help` first line to identify SU2 8.6.0.

Build the CAD/Gmsh adapter image from the repository root using `integration/container/Dockerfile`. For every run record the exact OCI image digest, `pip freeze`, `dpkg-query -W`, SU2 banner/build identity, and command. Do not use floating `latest` tags. The container is not an SU2 image and not a full isolation boundary by itself.

## Local API/job service

The service is a single-user development harness, defaulting to loopback, with an explicit 32+ character bearer secret, strict Pydantic input schema, SQLite job/event history, one active run, SSE events, cancellation, bounded wall time/resource limits, safe fixed command invocation, and manifest-driven artifact downloads. It accepts the registry envelope (`{"engine":"su2-wedge"|"cad-parametric","request":{...}}`) and the legacy flat wedge body for local compatibility; other engines are rejected by the local harness. `POST /v1/cad/intent` parses a deterministic CAD prompt into a validated request. A versioned typed job contract connects the browser SSE transport to this harness through a same-origin Vite dev proxy that injects the token server-side; browser code never holds a token, hostname, command, path, or environment. The CAD Job panel is in the extended demo build; the production browser profile is not wired to either engine, and production traffic is not enabled by default. The durable PostgreSQL route layer, worker loop, isolated solver-pod executor, and server-side engine registry are wired behind explicit `AEROFORGE_ENABLE_PRODUCTION_API=true` and `AEROFORGE_ENABLE_WORKER=true` gates with complete production configuration; without them, `production_app.py` stays fail-closed. There is no identity provider, per-user authorization, remote TLS, or production storage/retention/key management in this local harness.

```bash
.venv/bin/pip install -e 'integration[test]'
export AEROFORGE_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(36))')"
export AEROFORGE_ENABLE_RUNNER=true
export SU2_BIN=/absolute/path/to/SU2_CFD
# Pin the pipeline's CAD/Gmsh interpreter explicitly (the server's own
# interpreter cannot import cadquery/gmsh). Absolute path, not request input.
export AEROFORGE_PYTHON=/absolute/path/to/runner/venv/bin/python
# Keep the server on 127.0.0.1; do not bind this harness publicly.
.venv/bin/aeroforge-api
```

`python -m aeroforge_integration.server` is equivalent to `aeroforge-api`.

`exec_limited` applies conservative POSIX limits around the pipeline, but it is
not a sandbox: a platform that refuses a limit (macOS rejects `RLIMIT_AS`;
`RLIMIT_NPROC` counts per-UID processes, so it is applied on Linux only) is
warned about in the job log instead of being silently tolerated — check the
`warning: could not set ...` lines in `api-runner-raw.log` before trusting a
run's limits. Tools that write state into the run directory (ezdxf, FLTK)
are excluded from the sealed bundle.

`POST /v1/jobs` accepts typed engine requests for `su2-wedge` or `cad-parametric` (or the legacy flat wedge body), never a command/path or uploaded code, and requires an `Idempotency-Key` equal to the SHA-256 of the exact request body; a replay returns the original receipt with status 200 and `Idempotency-Replayed: true`. It returns `202` with a job id; use `GET /v1/jobs/{id}`, `GET /v1/jobs/{id}/events` (resumable by query parameter or `Last-Event-ID`), `POST /v1/jobs/{id}/cancel`, and manifest-declared artifact downloads. `cad-parametric` jobs do not need `SU2_BIN`; the server uses `AEROFORGE_PYTHON` when set, otherwise its own interpreter. The runner remains disabled by default. Remote bind requires an explicit risk acknowledgement, but **that flag does not make remote use secure or production-ready**. Do not use protected/customer/export-controlled data.

## Tests

```bash
.venv/bin/python -m unittest discover -s integration/tests -v
```

The suite includes real CadQuery/Gmsh CAD contract, adapter, mesh, CAM toolpath/G-code, intent, runner, local harness, and PostgreSQL API/worker CAD tests plus hand-written MSH input and local API contract tests. On Debian/Ubuntu install `libgl1 libglu1-mesa libopengl0 libxrender1 libxext6 libsm6 libxft2 libfontconfig1` before running CAD tests; CI does this in the `integration-contracts` job and verifies the CadQuery/Gmsh imports. The tests are not a substitute for a deployed solver-pod run, a pinned external SU2 run, or production readiness. The full unstructured-SU2 physics path remains `NOT_RUN`.
