"""Fail-closed unstructured SU2 restart extraction and wedge physics check.

This module maps restart values by PointID and actual coordinates, never by row
order. It interpolates fields onto horizontal cuts through the real mesh
triangles, finds a single compression jump per cut, and fits the shock line
across several cuts. Every input defect raises instead of producing a number.

The extraction is calibrated on the CAD wedge case. When theory parameters
(Mach and wedge angle) are supplied, the measured shock angle and pressure
ratio are compared with the weak oblique-shock solution using a documented
tolerance; otherwise the result remains diagnostic (`NOT_RUN`). Missing or
failed calibration never turns into a pass.
"""
from __future__ import annotations

from dataclasses import dataclass
import csv
import math
from pathlib import Path
import statistics
from typing import Iterable

REQUIRED_MARKERS = frozenset({"inlet", "outlet", "farfield", "wall"})
MIN_AREA = 1e-14


@dataclass(frozen=True)
class Mesh:
    nodes: tuple[tuple[float, float], ...]
    triangles: tuple[tuple[int, int, int], ...]
    boundaries: dict[str, tuple[tuple[int, int], ...]]

    def verify_markers(self) -> None:
        missing = REQUIRED_MARKERS - set(self.boundaries)
        if missing:
            raise ValueError(f"required physical markers missing: {', '.join(sorted(missing))}")
        mesh_edges: dict[tuple[int, int], int] = {}
        for a, b, c in self.triangles:
            for u, v in ((a, b), (b, c), (c, a)):
                key = tuple(sorted((u, v)))
                mesh_edges[key] = mesh_edges.get(key, 0) + 1
                if mesh_edges[key] > 2:
                    raise ValueError(f"non-manifold edge {key}")
        boundary = {edge for edge, count in mesh_edges.items() if count == 1}
        tagged: set[tuple[int, int]] = set()
        for marker, edges in self.boundaries.items():
            for u, v in edges:
                if u == v or min(u, v) < 0 or max(u, v) >= len(self.nodes):
                    raise ValueError(f"invalid boundary edge in {marker}: {(u, v)}")
                key = tuple(sorted((u, v)))
                if key in tagged:
                    raise ValueError(f"duplicate boundary edge {key}")
                tagged.add(key)
        if tagged != boundary:
            raise ValueError(
                f"boundary markers do not cover the mesh boundary: "
                f"missing={len(boundary - tagged)}, extra={len(tagged - boundary)}"
            )


@dataclass(frozen=True)
class RestartPoint:
    point_id: int
    x: float
    y: float
    rho: float
    mx: float
    my: float
    energy: float

    def state(self, gamma: float) -> tuple[float, float]:
        if not 1.0 < gamma <= 2.0 or not math.isfinite(gamma):
            raise ValueError("gamma must be finite and in (1, 2]")
        if self.rho <= 0:
            raise ValueError(f"point {self.point_id}: non-positive density")
        u, v = self.mx / self.rho, self.my / self.rho
        speed = math.hypot(u, v)
        pressure = (gamma - 1.0) * (self.energy - 0.5 * self.rho * speed * speed)
        if not math.isfinite(pressure) or pressure <= 0:
            raise ValueError(f"point {self.point_id}: non-positive or non-finite pressure")
        temperature_term = gamma * pressure / self.rho
        if temperature_term <= 0:
            raise ValueError(f"point {self.point_id}: non-positive sound-speed squared")
        mach = speed / math.sqrt(temperature_term)
        if not math.isfinite(mach):
            raise ValueError(f"point {self.point_id}: non-finite Mach")
        return pressure, mach


# ── strict readers ────────────────────────────────────────────────────────────

def read_su2_mesh(path: Path) -> Mesh:
    """Parse the exact SU2 2-D format written by mesh.convert_msh22_to_su2."""
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines or lines[0].split("=", 1)[0].strip() != "NDIME" or int(lines[0].split("=")[1]) != 2:
        raise ValueError("SU2 mesh must start with NDIME= 2")
    index = 1

    def take(key: str) -> int:
        nonlocal index
        if index >= len(lines) or lines[index].split("=", 1)[0].strip() != key:
            raise ValueError(f"expected {key} at mesh line {index + 1}")
        value = int(lines[index].split("=", 1)[1])
        index += 1
        return value

    n_nodes = take("NPOIN")
    nodes: dict[int, tuple[float, float]] = {}
    for _ in range(n_nodes):
        cols = lines[index].split()
        index += 1
        if len(cols) != 3:
            raise ValueError(f"expected x y id node row, got {cols!r}")
        x, y, raw_id = map(float, cols)
        node_id = int(raw_id)
        if node_id != raw_id or node_id in nodes:
            raise ValueError(f"duplicate or non-integer node id {raw_id}")
        if not all(math.isfinite(v) for v in (x, y)):
            raise ValueError(f"non-finite node coordinate for id {node_id}")
        nodes[node_id] = (x, y)
    if sorted(nodes) != list(range(n_nodes)):
        raise ValueError("SU2 node ids must be dense and 0-based")

    n_elements = take("NELEM")
    triangles: list[tuple[int, int, int]] = []
    for _ in range(n_elements):
        cols = list(map(int, lines[index].split()))
        index += 1
        if len(cols) != 4 or cols[0] != 5:
            raise ValueError(f"only linear triangle elements (type 5) are supported: {cols!r}")
        tri = tuple(cols[1:])
        if len(set(tri)) != 3 or any(i < 0 or i >= n_nodes for i in tri):
            raise ValueError(f"invalid triangle connectivity {tri}")
        a, b, c = (nodes[i] for i in tri)
        area = abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2
        if not math.isfinite(area) or area < MIN_AREA:
            raise ValueError(f"degenerate triangle {tri} (area {area:.6g})")
        triangles.append(tri)

    n_markers = take("NMARK")
    boundaries: dict[str, tuple[tuple[int, int], ...]] = {}
    for _ in range(n_markers):
        if not lines[index].startswith("MARKER_TAG="):
            raise ValueError(f"expected MARKER_TAG at mesh line {index + 1}")
        tag = lines[index].split("=", 1)[1].strip()
        index += 1
        if not tag or tag in boundaries:
            raise ValueError(f"empty or duplicate marker tag {tag!r}")
        if not lines[index].startswith("MARKER_ELEMS="):
            raise ValueError(f"expected MARKER_ELEMS at mesh line {index + 1}")
        count = int(lines[index].split("=", 1)[1])
        index += 1
        edges: list[tuple[int, int]] = []
        for _ in range(count):
            cols = list(map(int, lines[index].split()))
            index += 1
            if len(cols) != 3 or cols[0] != 3:
                raise ValueError(f"only line boundary elements (type 3) are supported: {cols!r}")
            edges.append((cols[1], cols[2]))
        boundaries[tag] = tuple(edges)
    if index != len(lines):
        raise ValueError("trailing rows in SU2 mesh")
    mesh = Mesh(tuple(nodes[i] for i in range(n_nodes)), tuple(triangles), boundaries)
    mesh.verify_markers()
    return mesh


def read_restart(path: Path, *, gamma: float = 1.4) -> list[RestartPoint]:
    with path.open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames:
            raise ValueError("restart CSV has no header")
        columns = {name.strip().strip('"').lower().replace(" ", ""): name for name in reader.fieldnames if name}
        aliases = {
            "pointid": ("pointid",), "x": ("x",), "y": ("y",),
            "rho": ("density", "rho"), "mx": ("momentum_x", "momentumx", "rhou"),
            "my": ("momentum_y", "momentumy", "rhov"),
            "energy": ("energy", "total_energy", "rhoe"),
        }
        fields: dict[str, str] = {}
        for name, options in aliases.items():
            key = next((columns[o] for o in options if o in columns), None)
            if key is None:
                raise ValueError(f"restart missing required field {name}")
            fields[name] = key
        points: list[RestartPoint] = []
        for row_number, row in enumerate(reader, start=2):
            values: dict[str, float] = {}
            for name, column in fields.items():
                raw = (row.get(column) or "").strip()
                try:
                    value = float(raw)
                except ValueError as exc:
                    raise ValueError(f"restart row {row_number} field {name} is malformed: {raw!r}") from exc
                if not math.isfinite(value):
                    raise ValueError(f"restart row {row_number} field {name} is non-finite")
                values[name] = value
            point_id = int(values["pointid"])
            if point_id != values["pointid"]:
                raise ValueError(f"restart row {row_number} has a non-integer PointID")
            # Validate the thermodynamic state at read time: bad pressure never
            # reaches the extraction stage.
            RestartPoint(point_id, values["x"], values["y"], values["rho"],
                         values["mx"], values["my"], values["energy"]).state(gamma)
            points.append(RestartPoint(point_id, values["x"], values["y"],
                                       values["rho"], values["mx"], values["my"],
                                       values["energy"]))
    return points


def verify_topology(mesh: Mesh, points: Iterable[RestartPoint], *, tolerance: float = 1e-9) -> dict[str, object]:
    """Match restart rows to mesh nodes by id and coordinates, not row order."""
    rows = list(points)
    ids = [p.point_id for p in rows]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate restart PointID")
    expected = set(range(len(mesh.nodes)))
    if set(ids) != expected:
        raise ValueError(
            f"restart PointID set does not match mesh nodes: "
            f"missing={len(expected - set(ids))}, extra={len(set(ids) - expected)}"
        )
    max_error = 0.0
    for point in rows:
        x, y = mesh.nodes[point.point_id]
        error = math.hypot(point.x - x, point.y - y)
        if not math.isfinite(error) or error > tolerance:
            raise ValueError(
                f"restart point {point.point_id} coordinate mismatch: "
                f"distance {error:.6g} exceeds {tolerance:.6g}"
            )
        max_error = max(max_error, error)
    return {
        "status": "PASSED", "points": len(rows), "max_coordinate_error_m": max_error,
        "ordering_assumed": False, "tolerance_m": tolerance,
    }


# ── unstructured sampling and jump detection ─────────────────────────────────

@dataclass(frozen=True)
class Sample:
    x: float
    pressure: float
    mach: float


def sample_cut(mesh: Mesh, points: list[RestartPoint], y: float, gamma: float) -> list[Sample]:
    """Interpolate nodal fields onto y=const by walking real triangle edges."""
    by_id = {p.point_id: p for p in points}
    out: list[Sample] = []
    for tri in mesh.triangles:
        vertices = [(i, mesh.nodes[i], by_id[i].state(gamma)) for i in tri]
        hits: list[tuple[float, float, float]] = []
        for (i0, p0, f0), (i1, p1, f1) in zip(vertices, vertices[1:] + vertices[:1]):
            y0, y1 = p0[1], p1[1]
            if (y0 <= y < y1) or (y1 <= y < y0):
                fraction = (y - y0) / (y1 - y0)
                x = p0[0] + fraction * (p1[0] - p0[0])
                pressure = f0[0] + fraction * (f1[0] - f0[0])
                mach = f0[1] + fraction * (f1[1] - f0[1])
                hits.append((x, pressure, mach))
                del i0, i1
        if len(hits) == 2:
            lo, hi = sorted(hits)
            if hi[0] == lo[0]:
                # A cut exactly on a mesh line can hit the same vertical edge
                # from both adjacent triangles; that is not a sample.
                continue
            mid = (hi[0] + lo[0]) / 2
            fraction = (mid - lo[0]) / (hi[0] - lo[0])
            pressure = lo[1] + fraction * (hi[1] - lo[1])
            mach = lo[2] + fraction * (hi[2] - lo[2])
            out.append(Sample(mid, pressure, mach))
    out.sort(key=lambda s: s.x)
    if len(out) < 3:
        raise ValueError(f"cut y={y} has only {len(out)} samples; need at least 3")
    for previous, current in zip(out, out[1:]):
        if current.x <= previous.x:
            raise ValueError(f"cut y={y} is not strictly ordered in x")
    if any(not math.isfinite(s.pressure) or s.pressure <= 0 or not math.isfinite(s.mach) for s in out):
        raise ValueError(f"cut y={y} has non-finite or non-positive field values")
    return out


def oblique_shock_theory(mach: float, theta_deg: float, gamma: float = 1.4) -> dict[str, float]:
    """Return the weak attached oblique-shock angle and pressure ratio."""
    if not all(math.isfinite(value) for value in (mach, theta_deg, gamma)):
        raise ValueError("theory inputs must be finite")
    if mach <= 1.0:
        raise ValueError("Mach number must be greater than 1 for an attached oblique shock")
    if not 1.0 < gamma <= 2.0:
        raise ValueError("gamma must be in (1, 2]")
    if not 0.0 < theta_deg < 90.0:
        raise ValueError("wedge angle must be between 0 and 90 degrees")
    theta = math.radians(theta_deg)
    mu = math.asin(1.0 / mach)

    def theta_of_beta(beta: float) -> float:
        if beta <= 0.0 or beta >= math.pi / 2:
            return 0.0
        numerator = mach * mach * math.sin(beta) ** 2 - 1.0
        denominator = mach * mach * (gamma + math.cos(2.0 * beta)) + 2.0
        if denominator == 0:
            return 0.0
        return math.atan(2.0 / math.tan(beta) * numerator / denominator)

    # The deflection relation rises from zero at the Mach angle to a maximum
    # and then falls. Find the first (weak) crossing by bracketing on a scan.
    steps = 2000
    lower = mu
    upper = math.pi / 2.0
    bracket = None
    previous_beta = lower
    for index in range(1, steps + 1):
        beta = lower + (upper - lower) * index / steps
        if theta_of_beta(beta) >= theta:
            bracket = (previous_beta, beta)
            break
        previous_beta = beta
    if bracket is None:
        raise ValueError("wedge angle exceeds the maximum attached oblique-shock deflection")
    lo, hi = bracket
    for _ in range(120):
        mid = (lo + hi) / 2.0
        if theta_of_beta(mid) < theta:
            lo = mid
        else:
            hi = mid
    beta = (lo + hi) / 2.0
    normal_mach = mach * math.sin(beta)
    pressure_ratio = (2.0 * gamma * normal_mach * normal_mach - (gamma - 1.0)) / (gamma + 1.0)
    if not math.isfinite(beta) or not math.isfinite(pressure_ratio) or pressure_ratio <= 1.0:
        raise ValueError("oblique-shock theory produced a non-physical result")
    return {
        "beta_deg": math.degrees(beta),
        "pressure_ratio": pressure_ratio,
        "normal_mach": normal_mach,
    }


def find_jump(samples: list[Sample], *, min_relative_jump: float) -> dict[str, float]:
    if min_relative_jump <= 0:
        raise ValueError("min_relative_jump must be positive")
    if len(samples) < 3:
        raise ValueError("cut has too few samples to detect a shock")

    # Upstream is the undisturbed left side of the cut. Using the leftmost
    # decile is independent of the shock location and robust to small mesh
    # interpolation noise.
    edge = max(3, len(samples) // 10)
    upstream = statistics.median(sample.pressure for sample in samples[:edge])
    if not math.isfinite(upstream) or upstream <= 0:
        raise ValueError("cut has non-positive or non-finite upstream pressure")
    downstream = max(sample.pressure for sample in samples)
    if not math.isfinite(downstream) or downstream <= upstream:
        raise ValueError("shock not detected on cut: largest pressure jump 0")
    relative = (downstream - upstream) / min(upstream, downstream)
    if relative < min_relative_jump:
        raise ValueError(f"shock not detected on cut: largest pressure jump {relative:.4g}")

    # Smooth the pressure profile over a small window. A shock on an
    # unstructured grid is spread across several triangles; one physical
    # compression region must count as one candidate, while two separated
    # compression regions must still be reported as ambiguous.
    n = len(samples)
    half = 2
    smoothed: list[float] = []
    for i in range(n):
        window = samples[max(0, i - half) : min(n, i + half + 1)]
        smoothed.append(sum(sample.pressure for sample in window) / len(window))
    diffs = [smoothed[i + 1] - smoothed[i] for i in range(n - 1)]
    max_diff = max(diffs)
    if not math.isfinite(max_diff) or max_diff <= 0:
        raise ValueError("shock not detected on cut: no positive pressure rise")
    gaps = sorted(samples[i + 1].x - samples[i].x for i in range(n - 1))
    median_gap = gaps[len(gaps) // 2]
    if not math.isfinite(median_gap) or median_gap <= 0:
        raise ValueError("cut samples are not strictly ordered in x")
    merge_distance = 8.0 * median_gap

    significant = [i for i, value in enumerate(diffs) if value >= 0.1 * max_diff]
    clusters = 0
    last_x: float | None = None
    for index in significant:
        x = samples[index + 1].x
        if last_x is None or x - last_x > merge_distance:
            clusters += 1
        last_x = x
    if clusters > 1:
        raise ValueError(f"multiple candidate jumps on cut: {clusters}")

    # Locate the shock at the half-pressure crossing of the smoothed profile.
    target = upstream + 0.5 * (downstream - upstream)
    shock_x: float | None = None
    for i in range(n - 1):
        if smoothed[i] < target <= smoothed[i + 1]:
            fraction = (target - smoothed[i]) / (smoothed[i + 1] - smoothed[i])
            shock_x = samples[i].x + fraction * (samples[i + 1].x - samples[i].x)
            break
    if shock_x is None or not math.isfinite(shock_x):
        raise ValueError("shock midpoint crossing not found on cut")
    return {
        "x": shock_x,
        "pressure_ratio": downstream / upstream,
        "relative_jump": relative,
        "upstream_pressure_pa": upstream,
        "downstream_pressure_pa": downstream,
        "samples": float(n),
    }


def analyze(
    mesh: Mesh,
    points: list[RestartPoint],
    *,
    y_levels: tuple[float, ...],
    gamma: float = 1.4,
    coordinate_tolerance: float = 1e-9,
    min_relative_jump: float = 0.05,
    mach: float | None = None,
    theta_deg: float | None = None,
    tolerance: float = 0.02,
) -> dict[str, object]:
    """Extract shock metrics and compare with theory when parameters are supplied."""
    if len(y_levels) < 2:
        raise ValueError("at least two horizontal cuts are required to fit a shock line")
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("tolerance must be finite and positive")
    if (mach is None) != (theta_deg is None):
        raise ValueError("mach and theta_deg must be supplied together")
    topology = verify_topology(mesh, points, tolerance=coordinate_tolerance)
    hits = []
    trips = []
    ratios: list[float] = []
    samples_total = 0
    for y in y_levels:
        if not math.isfinite(y):
            raise ValueError("cut level is not finite")
        jump = find_jump(sample_cut(mesh, points, y, gamma), min_relative_jump=min_relative_jump)
        hits.append((jump["x"], y))
        ratios.append(jump["pressure_ratio"])
        trips.append({"y_m": y, "x_m": jump["x"], "pressure_ratio": jump["pressure_ratio"]})
        samples_total += int(jump["samples"])
    xs = [h[0] for h in hits]
    ys = [h[1] for h in hits]
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    denominator = sum((value - mean_y) ** 2 for value in ys)
    if denominator <= 0:
        raise ValueError("cut levels are degenerate")
    slope = sum((x - mean_x) * (y - mean_y) for x, y in hits) / denominator
    if not math.isfinite(slope) or abs(slope) < 1e-12:
        raise ValueError("shock line fit is degenerate")
    beta = math.degrees(math.atan2(1.0, slope))
    beta = min(beta, 180.0 - beta)
    measured_pressure_ratio = sum(ratios) / len(ratios)
    report: dict[str, object] = {
        "schema": "aeroforge.unstructured-extraction.v1",
        "topology": topology,
        "method": "PointID+coordinate mapping, triangle-edge linear interpolation, smoothed single-jump midpoint fit",
        "ordering_assumed": False,
        "shock": {
            "beta_deg": beta,
            "beta_deg_diagnostic": beta,
            "pressure_ratio": measured_pressure_ratio,
            "pressure_ratio_diagnostic": measured_pressure_ratio,
            "cuts": len(hits),
            "cut_samples": trips,
            "samples": samples_total,
            "min_relative_jump": min_relative_jump,
        },
    }
    if mach is None or theta_deg is None:
        report["physics_verification"] = {
            "status": "NOT_RUN",
            "passed": False,
            "reason": "theory comparison requires mach and theta_deg; extraction is diagnostic only",
        }
        return report
    theory = oblique_shock_theory(mach, theta_deg, gamma)
    beta_error = (beta - theory["beta_deg"]) / theory["beta_deg"] * 100.0
    pressure_error = ((measured_pressure_ratio - theory["pressure_ratio"])
                      / theory["pressure_ratio"] * 100.0)
    tolerance_percent = tolerance * 100.0
    passed = abs(beta_error) <= tolerance_percent and abs(pressure_error) <= tolerance_percent
    report["physics_verification"] = {
        "status": "PASSED" if passed else "FAILED",
        "passed": passed,
        "theory": {
            "model": "weak attached oblique shock, calorically perfect ideal gas",
            "mach": mach,
            "theta_deg": theta_deg,
            "gamma": gamma,
            "beta_deg": theory["beta_deg"],
            "pressure_ratio": theory["pressure_ratio"],
        },
        "measured": {
            "beta_deg": beta,
            "pressure_ratio": measured_pressure_ratio,
            "cuts": len(hits),
        },
        "errors_percent": {
            "beta_deg": beta_error,
            "pressure_ratio": pressure_error,
        },
        "tolerance_percent": tolerance_percent,
        "criteria": "abs(beta error) and abs(pressure-ratio error) must each be within tolerance_percent of weak oblique-shock theory",
    }
    if not passed:
        report["physics_verification"]["reason"] = (
            f"measured beta {beta:.3f} deg / pressure ratio {measured_pressure_ratio:.4f} "
            f"differ from theory {theory['beta_deg']:.3f} deg / {theory['pressure_ratio']:.4f} "
            f"beyond {tolerance_percent:g}%"
        )
    return report


def main() -> None:
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mesh", type=Path)
    parser.add_argument("restart", type=Path)
    parser.add_argument("--y-levels", required=True, help="comma-separated horizontal cut levels")
    parser.add_argument("--gamma", type=float, default=1.4)
    parser.add_argument("--mach", type=float)
    parser.add_argument("--theta-deg", type=float)
    parser.add_argument("--tolerance-pct", type=float, default=2.0)
    args = parser.parse_args()
    levels = tuple(float(value) for value in args.y_levels.split(",") if value.strip())
    report = analyze(
        read_su2_mesh(args.mesh),
        read_restart(args.restart, gamma=args.gamma),
        y_levels=levels,
        gamma=args.gamma,
        mach=args.mach,
        theta_deg=args.theta_deg,
        tolerance=args.tolerance_pct / 100.0,
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
