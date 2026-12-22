"""Pipeline diagnostics for an unstructured wedge run: topology gate + extraction.

Two distinct duties, deliberately with different failure semantics:

1. Topology gate (hard fail). Restart rows are matched to the solve mesh by
   PointID *and* actual coordinates — never by row order. A mismatch means
   this restart does not belong to this mesh, so the run is not evidence
   about the case it claims to solve and the pipeline must not seal a bundle.
2. Shock extraction and theory comparison. The extractor estimates the shock
   line and pressure jump from the field. With Mach and wedge angle supplied,
   it compares those values with weak oblique-shock theory at a documented
   tolerance and records PASSED or FAILED. Without those parameters it stays
   diagnostic (`NOT_RUN`). An extraction failure (no detectable shock,
   ambiguous jumps, ...) is recorded verbatim as `NOT_RUN`; it does not abort
   the bundle, because a bundle that honestly reports "diagnostics could not
   extract a shock" is useful evidence, whereas a silent pass would not be.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .unstructured import analyze, read_restart, read_su2_mesh, verify_topology

# Horizontal cut levels as deterministic fractions of the mesh y-extent.
# A CAD wedge mesh has a raised aft wall/corner: the cuts stay in the
# post-shock pressure plateau before the ramp-corner expansion fan lowers the
# pressure on the coarse baseline grid. A mesh with only a flat bottom wall
# (synthetic contract meshes) spreads cuts over more of its height so the
# shock-line fit has more than one resolved x sample. The selected levels are
# recorded in every summary.
CUT_FRACTIONS = (0.2, 0.4, 0.6, 0.8)
WEDGE_AFT_WALL_CUT_FRACTIONS = (0.2, 0.25, 0.3, 0.35)


def _topology_tolerance(mesh) -> float:
    xs = [node[0] for node in mesh.nodes]
    ys = [node[1] for node in mesh.nodes]
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-12)
    # Absorbs restart-CSV print rounding: 1e-7 of the domain span is still
    # orders of magnitude below any mesh spacing used here (smallest target
    # size 5e-3 m), so a genuinely wrong restart/mesh pairing still fails.
    return max(1e-9, span * 1e-7)


def cut_levels(mesh) -> tuple[float, ...]:
    ys = [node[1] for node in mesh.nodes]
    ymin, ymax = min(ys), max(ys)
    wall_y = [mesh.nodes[index][1] for edge in mesh.boundaries.get("wall", ()) for index in edge]
    fractions = (
        WEDGE_AFT_WALL_CUT_FRACTIONS
        if wall_y and max(wall_y) - ymin > 0.05 * (ymax - ymin)
        else CUT_FRACTIONS
    )
    return tuple(ymin + fraction * (ymax - ymin) for fraction in fractions)


def diagnose(
    mesh_path: Path,
    restart_path: Path,
    *,
    gamma: float = 1.4,
    mach: float | None = None,
    theta_deg: float | None = None,
    tolerance: float = 0.02,
    min_relative_jump: float = 0.05,
) -> dict[str, object]:
    """Verify restart<->mesh topology, then extract and grade shock metrics.

    Raises ValueError (or OSError) if the mesh/restart cannot be read or the
    topology gate fails. Extraction problems are returned as `NOT_RUN`, not
    raised. Theory comparison is emitted only when mach and theta_deg are set.
    """
    mesh = read_su2_mesh(mesh_path)
    points = read_restart(restart_path, gamma=gamma)
    coordinate_tolerance = _topology_tolerance(mesh)
    topology = verify_topology(mesh, points, tolerance=coordinate_tolerance)
    levels = cut_levels(mesh)
    extraction: dict[str, object] | None = None
    extraction_error: str | None = None
    try:
        extraction = analyze(
            mesh,
            points,
            y_levels=levels,
            gamma=gamma,
            coordinate_tolerance=coordinate_tolerance,
            min_relative_jump=min_relative_jump,
            mach=mach,
            theta_deg=theta_deg,
            tolerance=tolerance,
        )
    except ValueError as exc:
        extraction_error = str(exc)
    if extraction is not None:
        verification = dict(extraction["physics_verification"])
    else:
        verification = {
            "status": "NOT_RUN",
            "passed": False,
            "reason": f"unstructured extraction failed: {extraction_error}",
        }
    return {
        "schema": "aeroforge.pipeline-diagnostics.v1",
        "topology": topology,
        "cut_levels_m": list(levels),
        "extraction": extraction,
        "extraction_error": extraction_error,
        "physics_verification": verification,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mesh", type=Path)
    parser.add_argument("restart", type=Path)
    parser.add_argument("--outdir", type=Path, required=True)
    parser.add_argument("--gamma", type=float, default=1.4)
    parser.add_argument("--mach", type=float)
    parser.add_argument("--theta-deg", type=float)
    parser.add_argument("--tolerance-pct", type=float, default=2.0)
    args = parser.parse_args()
    if (args.mach is None) != (args.theta_deg is None):
        parser.error("--mach and --theta-deg must be supplied together")
    if not (args.tolerance_pct > 0):
        parser.error("--tolerance-pct must be positive")
    args.outdir.mkdir(parents=True, exist_ok=True)
    try:
        result = diagnose(
            args.mesh,
            args.restart,
            gamma=args.gamma,
            mach=args.mach,
            theta_deg=args.theta_deg,
            tolerance=args.tolerance_pct / 100.0,
        )
    except (ValueError, OSError) as exc:
        # Hard gate: preserve a machine-readable failure record, exit non-zero
        # so the pipeline refuses to seal a bundle for this run.
        failure = {
            "schema": "aeroforge.topology-summary.v1",
            "status": "FAILED",
            "passed": False,
            "error": str(exc),
            "limitations": [
                "restart rows could not be matched to the solve mesh by PointID and coordinates; "
                "no bundle may claim this restart as evidence for this mesh"
            ],
        }
        (args.outdir / "topology-summary.json").write_text(
            json.dumps(failure, indent=2) + "\n", encoding="utf-8"
        )
        print(f"topology verification FAILED: {exc}", file=sys.stderr)
        raise SystemExit(3)
    (args.outdir / "unstructured-summary.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )
    # The evidence gate reads topology-summary.json for BOTH pass and fail.
    # On success emit the verified coordinate-based topology record; on
    # failure the block above emits the FAILED record and exits 3.
    (args.outdir / "topology-summary.json").write_text(
        json.dumps({
            "schema": "aeroforge.topology-summary.v1",
            "passed": result["topology"]["status"] == "PASSED",
            **dict(result["topology"]),
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    (args.outdir / "verification.json").write_text(
        json.dumps(result["physics_verification"], indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
