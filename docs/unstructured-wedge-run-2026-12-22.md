# Unstructured CAD wedge SU2 run and calibration — 2026-12-22

**Scope:** CadQuery wedge -> Gmsh unstructured triangles -> SU2 v8.6.0 Euler,
M = 5.5, theta = 10 deg, gamma = 1.4. Evidence lives under
`build/integration-wedge-matrix/` (gitignored run output, not committed).

## Root cause found

1. `integration/run_wedge_pipeline.sh` ran the structured generator
   `scripts/build-su2-wedge.py`, then replaced its mesh with the Gmsh mesh. The
   config was not wrong for the structured case but used
   `SLOPE_LIMITER_FLOW=VENKATAKRISHNAN`; on the unstructured triangles that
   limiter held the density residual at a flat floor around `-1.336` for 3000
   iterations despite a valid field and coordinate-verified topology.
2. `unstructured.py` hard-coded `physics_verification: NOT_RUN`, and its old
   window-jump detector rejected the broad smeared shock as
   `multiple candidate jumps on cut: 3`.
3. Two evidence wiring gaps surfaced in the matrix run: successful runs did not
   write `topology-summary.json`, and the matrix redirected pipeline stdout
   into a file inside the hashed workdir (`matrix-run.log`) that was included in
   the manifest before the pipeline finished appending to it. Both caused
   spurious hash/topology failures in `evidence.py`.

## One-factor solver checks (same 0.04 mesh, 2780 nodes / 5311 triangles)

| Variant | Result |
|---|---|
| MUSCL + VENKATAKRISHNAN, CFL 2 (old baseline) | 3000 iters, residual `-1.3366`, not converged |
| First-order, CFL 2 | converged at iter 320, residual `-8.0031`; diffusive, pressure plateau too low |
| First-order, CFL 5 | converged at iter 139, residual `-8.0598`; diffusive |
| MUSCL + BARTH_JESPERSEN, CFL 2 | 3000 iters, residual `-1.3324`, not converged |
| MUSCL + VENKATAKRISHNAN, CFL 0.5 or coeff 1.0 | still dripping near `-1.9` at timeout, not converged |
| MUSCL + no limiter, CFL 2 | converged at iter 274, residual `-8.0421`, but visible Gibbs undershoot/overshoot near shock |
| **MUSCL + VAN_ALBADA_EDGE, CFL 2** | **converged at iter 434, residual `-8.02496`, selected** |

The selected second-order case converges cleanly on both grids and preserves a
sharp post-shock plateau.

## Final two-grid matrix run

Command:

```sh
LD_LIBRARY_PATH=/tmp/aeroforge-libs/root/usr/lib/x86_64-linux-gnu PYTHON=.venv/bin/python \
  ./integration/run_wedge_matrix.sh \
  --workdir-root build/integration-wedge-matrix \
  --su2-bin /tmp/SU2-install/bin/SU2_CFD \
  --sizes 0.04,0.02
```

SU2 binary: `/tmp/SU2-install/bin/SU2_CFD`, banner
`SU2 v8.6.0 "Harrier"`, archive SHA-256 verified
`b306dcb7e76caec54e376542916aae14a32abd6c2f6fa8b871ec10ffe80b41ac`.

| Target size | Nodes / tris | Last iter / density residual | Topology | Physics: beta (err) | Physics: p2/p1 (err) | Elapsed | Bundle SHA-256 |
|---|---:|---|---|---|---|---:|---|
| 0.04 m | 2780 / 5311 | 434 / `-8.024958562` | PASSED, 2780 pts, max coord error 0.0 | 18.639 deg (+1.37%) | 3.3845 (+1.19%) | 2 s | `10796aacd6e7f79880a0af863f73e96830737165c58ff0d8690cee8749841fe3` |
| 0.02 m | 10663 / 20831 | 543 / `-8.001984074` | PASSED, 10663 pts, max coord error 0.0 | 18.531 deg (+0.79%) | 3.3817 (+1.10%) | 7 s | `4588d0f5a11ee9507a7a9f02fd66c89d76a4338172d0ec8f21cf4924beb61c91` |

Theory (weak oblique shock): beta = 18.3869 deg, p2/p1 = 3.34476; acceptance
tolerance is 2% for each quantity. Both grids pass every run gate:
`topology=PASSED`, `residual=PASSED`, `physics=PASSED`.

The matrix-level result is **BLOCKED**, not failed: the local sandbox has no
container image or deployment runner identity, so `runtime_is_complete` is
false (`image_digest=UNRECORDED`, `runner_identity=MISSING`). Each row's
remaining issues are exactly `immutable runtime identity is missing` and
`manifest production gate is not PASSED`. Supplying a reviewed runner identity
file and immutable image digest in a real runner is required to make the matrix
gate PASSED; do not invent those values locally.

A coarse 0.08 m probe converged the residual but failed the 2% physics check
(beta error +12.9%, pressure-ratio error -9.4%), so the matrix default is now
`0.04,0.02` and 0.08 is not used as validation evidence.

## Extractor calibration

`integration/aeroforge_integration/unstructured.py` now:

- maps restart points by PointID and coordinates, never row order;
- uses the median of the leftmost decile of each cut as upstream pressure;
- smooths the pressure profile over a small window, counts significant positive
  pressure-rise clusters separated by more than `8 * median_sample_spacing`, and
  rejects genuinely multiple separate jumps;
- locates the shock at the half-pressure crossing of the smoothed profile and
  reports the peak post-shock pressure ratio;
- fits the shock line across cuts and compares beta and p2/p1 with weak
  oblique-shock theory when `mach` and `theta_deg` are supplied; without those
  parameters it stays `NOT_RUN`;
- records theory, measured values, errors, tolerance, and criteria in
  `verification.json` / `solver.json`.

`pipeline_diagnostics.py` selects deterministic cut fractions: `(0.2, 0.25,
0.3, 0.35)` of the mesh y-extent for a wedge with a raised aft wall (keeping
cuts in the post-shock plateau before the ramp-corner expansion fan), and
`(0.2, 0.4, 0.6, 0.8)` for flat-bottom synthetic contract meshes. Successful
runs now also write `topology-summary.json` with `passed=true`.

## Files changed by this workstream

- `integration/aeroforge_integration/unstructured.py`
- `integration/aeroforge_integration/pipeline_diagnostics.py`
- `integration/run_wedge_pipeline.sh`
- `integration/run_wedge_matrix.sh`
- `scripts/build-su2-wedge.py` (`--unstructured` config-only mode; default
  structured mode unchanged)
- `integration/tests/test_unstructured.py`
- `integration/tests/test_pipeline_diagnostics.py`
- `integration/tests/test_su2_unstructured_case.py` (new)
- `docs/unstructured-wedge-run-2026-12-22.md` (this report)

## Verification run

- Focused suites (`test_unstructured`, `test_pipeline_diagnostics`,
  `test_postprocess`, `test_su2_unstructured_case`): **33 tests OK**.
- Full integration suite without PostgreSQL env: **188 tests OK (28 skipped)**.
- `bash -n integration/run_wedge_pipeline.sh integration/run_wedge_matrix.sh`:
  OK.
- Real matrix run: both grids exit 0; all three per-run gates PASSED; matrix
  blocked only on missing deployed runner identity (above).

## Follow-ups outside this workstream's file ownership

- `.github/workflows/ci.yml` (`runner-image` smoke) and
  `scripts/smoke-solver-pod.py` still assert `verification.json` status is
  `NOT_RUN`. With the calibrated extractor the M=5.5, theta=10, size=0.04
  pipeline now emits `PASSED`; those assertions must be updated by the CI
  owner or the CI smoke job will fail.
- `docs/production-operator-handoff.md` still shows matrix sizes
  `0.08,0.04`; the validated default pair is now `0.04,0.02` (0.08 fails the
  2% physics check due to coarse-grid diffusion).
- `integration/container/Dockerfile` already copies
  `scripts/build-su2-wedge.py`, so `--unstructured` works in the runner image
  without a Dockerfile edit.
- A real matrix PASSED still requires a digest-pinned reviewed runner identity
  (`AEROFORGE_RUNNER_IDENTITY` and `AEROFORGE_IMAGE_DIGEST`).
