// Object snapping for the browser CAD Studio sketch.
//
// Snaps are deterministic geometry queries against visible sketch entities.
// They are drafting aids only; they do not modify documents. Supported snaps:
// endpoint, intersection, midpoint, center, quadrant, and nearest.
// Ellipse curves are used for center/quadrant snaps only (no intersection or
// nearest for ellipses in this version).

import {
  arcPoint,
  arcSweepDeg,
  ellipsePolyline,
  entityBounds,
  normalizeAngleDeg,
  rectangleCorners,
  splinePoints,
  type CadSketchDocument,
  type Point,
  type SketchEntity,
} from './cadSketch';

export type SnapKind = 'endpoint' | 'midpoint' | 'center' | 'quadrant' | 'intersection' | 'nearest';

export interface SnapResult {
  point: Point;
  kind: SnapKind;
  entityIds: string[];
}

export interface SnapOptions {
  tolerance: number;
  modes?: readonly SnapKind[];
}

export const SNAP_PRIORITY: readonly SnapKind[] = [
  'endpoint',
  'intersection',
  'midpoint',
  'center',
  'quadrant',
  'nearest',
];

export const DEFAULT_SNAP_MODES: readonly SnapKind[] = SNAP_PRIORITY;

const EPS = 1e-9;

interface Candidate {
  point: Point;
  kind: SnapKind;
  entityIds: string[];
  distance: number;
}

interface SegmentCurve {
  entityId: string;
  a: Point;
  b: Point;
}

interface CircularCurve {
  entityId: string;
  center: Point;
  radius: number;
  startAngleDeg?: number;
  endAngleDeg?: number;
}

function distance(a: Point, b: Point): number {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

function pointInExpandedBounds(entity: SketchEntity, world: Point, tolerance: number): boolean {
  const box = entityBounds(entity);
  return (
    world.x >= box.minX - tolerance &&
    world.x <= box.maxX + tolerance &&
    world.y >= box.minY - tolerance &&
    world.y <= box.maxY + tolerance
  );
}

function angleOnArc(point: Point, curve: CircularCurve): boolean {
  if (curve.startAngleDeg === undefined || curve.endAngleDeg === undefined) return true;
  const sweep = arcSweepDeg(curve.startAngleDeg, curve.endAngleDeg);
  const angle = (Math.atan2(point.y - curve.center.y, point.x - curve.center.x) * 180) / Math.PI;
  const delta = normalizeAngleDeg(angle - curve.startAngleDeg);
  return delta <= sweep + 1e-6 || Math.abs(sweep) >= 360 - 1e-6;
}

function ellipseAxisPoint(
  center: Point,
  radiusX: number,
  radiusY: number,
  rotationDeg: number,
  angleRad: number,
): Point {
  const rotation = (rotationDeg * Math.PI) / 180;
  const cosR = Math.cos(rotation);
  const sinR = Math.sin(rotation);
  const localX = radiusX * Math.cos(angleRad);
  const localY = radiusY * Math.sin(angleRad);
  return {
    x: center.x + localX * cosR - localY * sinR,
    y: center.y + localX * sinR + localY * cosR,
  };
}

function segmentIntersection(a: Point, b: Point, c: Point, d: Point): Point | null {
  const rx = b.x - a.x;
  const ry = b.y - a.y;
  const sx = d.x - c.x;
  const sy = d.y - c.y;
  const denominator = rx * sy - ry * sx;
  if (Math.abs(denominator) < 1e-12) return null;
  const qpx = c.x - a.x;
  const qpy = c.y - a.y;
  const t = (qpx * sy - qpy * sx) / denominator;
  const u = (qpx * ry - qpy * rx) / denominator;
  if (t < -EPS || t > 1 + EPS || u < -EPS || u > 1 + EPS) return null;
  const clampedT = Math.max(0, Math.min(1, t));
  return { x: a.x + rx * clampedT, y: a.y + ry * clampedT };
}

function segmentCircleIntersections(segment: SegmentCurve, curve: CircularCurve): Point[] {
  const dx = segment.b.x - segment.a.x;
  const dy = segment.b.y - segment.a.y;
  const fx = segment.a.x - curve.center.x;
  const fy = segment.a.y - curve.center.y;
  const qa = dx * dx + dy * dy;
  if (qa < 1e-18) return [];
  const qb = 2 * (fx * dx + fy * dy);
  const qc = fx * fx + fy * fy - curve.radius * curve.radius;
  const discriminant = qb * qb - 4 * qa * qc;
  if (discriminant < -1e-9) return [];
  const root = Math.sqrt(Math.max(0, discriminant));
  const ts = discriminant <= 1e-9 ? [-qb / (2 * qa)] : [(-qb - root) / (2 * qa), (-qb + root) / (2 * qa)];
  const points: Point[] = [];
  for (const t of ts) {
    if (t < -EPS || t > 1 + EPS) continue;
    const clampedT = Math.max(0, Math.min(1, t));
    const point = { x: segment.a.x + dx * clampedT, y: segment.a.y + dy * clampedT };
    if (angleOnArc(point, curve)) points.push(point);
  }
  return points;
}

function circleCircleIntersections(first: CircularCurve, second: CircularCurve): Point[] {
  const dx = second.center.x - first.center.x;
  const dy = second.center.y - first.center.y;
  const d = Math.hypot(dx, dy);
  if (d < 1e-12) return [];
  if (d > first.radius + second.radius + 1e-9) return [];
  if (d < Math.abs(first.radius - second.radius) - 1e-9) return [];
  const a = (first.radius * first.radius - second.radius * second.radius + d * d) / (2 * d);
  const hSquared = first.radius * first.radius - a * a;
  const h = Math.sqrt(Math.max(0, hSquared));
  const baseX = first.center.x + (a * dx) / d;
  const baseY = first.center.y + (a * dy) / d;
  const offsetX = (-dy / d) * h;
  const offsetY = (dx / d) * h;
  const points = h <= 1e-9
    ? [{ x: baseX, y: baseY }]
    : [
        { x: baseX + offsetX, y: baseY + offsetY },
        { x: baseX - offsetX, y: baseY - offsetY },
      ];
  return points.filter((point) => angleOnArc(point, first) && angleOnArc(point, second));
}

function nearestPointOnSegment(point: Point, segment: SegmentCurve): Point {
  const dx = segment.b.x - segment.a.x;
  const dy = segment.b.y - segment.a.y;
  const lengthSq = dx * dx + dy * dy;
  if (lengthSq < 1e-18) return { ...segment.a };
  const t = Math.max(0, Math.min(1, ((point.x - segment.a.x) * dx + (point.y - segment.a.y) * dy) / lengthSq));
  return { x: segment.a.x + dx * t, y: segment.a.y + dy * t };
}

function nearestPointOnCircle(point: Point, curve: CircularCurve): Point | null {
  const dx = point.x - curve.center.x;
  const dy = point.y - curve.center.y;
  const length = Math.hypot(dx, dy);
  if (length < 1e-12) return null;
  const candidate = {
    x: curve.center.x + (dx / length) * curve.radius,
    y: curve.center.y + (dy / length) * curve.radius,
  };
  return angleOnArc(candidate, curve) ? candidate : null;
}

/**
 * Find the best object snap for a world point. Returns null when no candidate
 * is inside the tolerance or when the document has no eligible geometry.
 */
export function findSnap(doc: CadSketchDocument, world: Point, options: SnapOptions): SnapResult | null {
  if (!doc || !Array.isArray(doc.entities) || !world) return null;
  if (!Number.isFinite(world.x) || !Number.isFinite(world.y)) return null;
  if (!options || !Number.isFinite(options.tolerance) || options.tolerance <= 0) return null;
  const modes = options.modes ?? DEFAULT_SNAP_MODES;
  if (!Array.isArray(modes) || modes.length === 0) return null;
  const modeSet = new Set(modes);
  const tolerance = options.tolerance;
  const layers = new Map(doc.layers.map((layer) => [layer.id, layer]));
  const candidates: Candidate[] = [];
  const segments: SegmentCurve[] = [];
  const circles: CircularCurve[] = [];

  const addCandidate = (point: Point, kind: SnapKind, entityIds: string[]): void => {
    if (!modeSet.has(kind)) return;
    const d = distance(point, world);
    if (d <= tolerance) candidates.push({ point: { x: point.x, y: point.y }, kind, entityIds, distance: d });
  };

  const addSegment = (entityId: string, a: Point, b: Point): void => {
    segments.push({ entityId, a, b });
  };

  for (const entity of doc.entities) {
    const layer = layers.get(entity.layer);
    if (layer && !layer.visible) continue;
    if (!pointInExpandedBounds(entity, world, tolerance)) continue;
    const id = entity.id;
    switch (entity.type) {
      case 'line': {
        addCandidate(entity.p1, 'endpoint', [id]);
        addCandidate(entity.p2, 'endpoint', [id]);
        addCandidate(
          { x: (entity.p1.x + entity.p2.x) / 2, y: (entity.p1.y + entity.p2.y) / 2 },
          'midpoint',
          [id],
        );
        addSegment(id, entity.p1, entity.p2);
        break;
      }
      case 'polyline': {
        const points = entity.points;
        for (const point of points) addCandidate(point, 'endpoint', [id]);
        for (let index = 1; index < points.length; index += 1) {
          const a = points[index - 1];
          const b = points[index];
          addSegment(id, a, b);
          addCandidate({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, 'midpoint', [id]);
        }
        if (entity.closed && points.length >= 2) {
          const a = points[points.length - 1];
          const b = points[0];
          addSegment(id, a, b);
          addCandidate({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, 'midpoint', [id]);
        }
        break;
      }
      case 'rectangle': {
        const corners = rectangleCorners(entity);
        for (let index = 0; index < corners.length; index += 1) {
          const a = corners[index];
          const b = corners[(index + 1) % corners.length];
          addCandidate(a, 'endpoint', [id]);
          addCandidate({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, 'midpoint', [id]);
          addSegment(id, a, b);
        }
        const center = {
          x: (corners[0].x + corners[2].x) / 2,
          y: (corners[0].y + corners[2].y) / 2,
        };
        addCandidate(center, 'center', [id]);
        break;
      }
      case 'circle': {
        addCandidate(entity.center, 'center', [id]);
        for (const angle of [0, 90, 180, 270]) {
          addCandidate(arcPoint(entity.center, entity.radius, angle), 'quadrant', [id]);
        }
        circles.push({ entityId: id, center: entity.center, radius: entity.radius });
        break;
      }
      case 'arc': {
        addCandidate(entity.center, 'center', [id]);
        addCandidate(arcPoint(entity.center, entity.radius, entity.startAngleDeg), 'endpoint', [id]);
        addCandidate(arcPoint(entity.center, entity.radius, entity.endAngleDeg), 'endpoint', [id]);
        const sweep = arcSweepDeg(entity.startAngleDeg, entity.endAngleDeg);
        addCandidate(arcPoint(entity.center, entity.radius, entity.startAngleDeg + sweep / 2), 'midpoint', [id]);
        for (const cardinal of [0, 90, 180, 270]) {
          const delta = normalizeAngleDeg(cardinal - entity.startAngleDeg);
          if (delta <= sweep + 1e-9) {
            addCandidate(arcPoint(entity.center, entity.radius, cardinal), 'quadrant', [id]);
          }
        }
        circles.push({
          entityId: id,
          center: entity.center,
          radius: entity.radius,
          startAngleDeg: entity.startAngleDeg,
          endAngleDeg: entity.endAngleDeg,
        });
        break;
      }
      case 'ellipse': {
        addCandidate(entity.center, 'center', [id]);
        const rotation = entity.rotationDeg ?? 0;
        for (const angle of [0, Math.PI / 2, Math.PI, (3 * Math.PI) / 2]) {
          addCandidate(
            ellipseAxisPoint(entity.center, entity.radiusX, entity.radiusY, rotation, angle),
            'quadrant',
            [id],
          );
        }
        break;
      }
      case 'spline': {
        const curve = splinePoints(entity, 8);
        if (curve.length >= 2) {
          addCandidate(curve[0], 'endpoint', [id]);
          addCandidate(curve[curve.length - 1], 'endpoint', [id]);
          addCandidate(curve[Math.floor((curve.length - 1) / 2)], 'midpoint', [id]);
          for (let index = 1; index < curve.length; index += 1) {
            addSegment(id, curve[index - 1], curve[index]);
          }
        } else if (entity.points.length > 0) {
          addCandidate(entity.points[0], 'endpoint', [id]);
        }
        break;
      }
      case 'text':
      case 'dimension':
        break;
    }
  }

  if (modeSet.has('intersection')) {
    for (let firstIndex = 0; firstIndex < segments.length; firstIndex += 1) {
      for (let secondIndex = firstIndex + 1; secondIndex < segments.length; secondIndex += 1) {
        const first = segments[firstIndex];
        const second = segments[secondIndex];
        if (first.entityId === second.entityId) continue;
        const point = segmentIntersection(first.a, first.b, second.a, second.b);
        if (point) addCandidate(point, 'intersection', [first.entityId, second.entityId]);
      }
    }
    for (const segment of segments) {
      for (const circle of circles) {
        if (segment.entityId === circle.entityId) continue;
        for (const point of segmentCircleIntersections(segment, circle)) {
          addCandidate(point, 'intersection', [segment.entityId, circle.entityId]);
        }
      }
    }
    for (let firstIndex = 0; firstIndex < circles.length; firstIndex += 1) {
      for (let secondIndex = firstIndex + 1; secondIndex < circles.length; secondIndex += 1) {
        const first = circles[firstIndex];
        const second = circles[secondIndex];
        if (first.entityId === second.entityId) continue;
        for (const point of circleCircleIntersections(first, second)) {
          addCandidate(point, 'intersection', [first.entityId, second.entityId]);
        }
      }
    }
  }

  if (modeSet.has('nearest')) {
    for (const segment of segments) {
      addCandidate(nearestPointOnSegment(world, segment), 'nearest', [segment.entityId]);
    }
    for (const circle of circles) {
      const point = nearestPointOnCircle(world, circle);
      if (point) addCandidate(point, 'nearest', [circle.entityId]);
    }
  }

  if (candidates.length === 0) return null;
  candidates.sort((left, right) => {
    const priority = SNAP_PRIORITY.indexOf(left.kind) - SNAP_PRIORITY.indexOf(right.kind);
    if (priority !== 0) return priority;
    return left.distance - right.distance;
  });
  const best = candidates[0];
  return { point: best.point, kind: best.kind, entityIds: [...new Set(best.entityIds)] };
}

// Re-export helper for callers that want ellipse sampling near snap previews.
export { ellipsePolyline };
