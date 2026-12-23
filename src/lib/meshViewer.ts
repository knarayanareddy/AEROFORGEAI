// Deterministic 3D mesh projection and shading helpers for the STL preview.
//
// This is a lightweight Canvas 2D mesh renderer: rotate around the mesh centre,
// project with a perspective or orthographic camera, shade triangles with a
// simple two-sided Lambert term, and sort far-to-near. It is not a CAD kernel,
// a B-rep renderer, or a certified geometry viewer.

import { meshBounds3, type MeshBounds3, type Triangle3, type Vec3 } from './cadArtifacts';

export type MeshProjection = 'perspective' | 'orthographic';
export type MeshRenderMode = 'shaded' | 'wireframe';

export interface MeshViewState {
  yawDeg: number;
  pitchDeg: number;
  zoom: number;
  projection: MeshProjection;
  mode: MeshRenderMode;
}

export interface ProjectedPoint {
  x: number;
  y: number;
  /** Distance from the camera; larger values are farther away. */
  depth: number;
}

export interface RenderableTriangle {
  points: [ProjectedPoint, ProjectedPoint, ProjectedPoint];
  depth: number;
  fill: string;
  shade: number;
}

export interface MeshRenderGeometry {
  triangles: RenderableTriangle[];
  bounds: MeshBounds3;
  totalTriangles: number;
  drawnTriangles: number;
  skippedDegenerate: number;
  truncated: number;
}

export const DEFAULT_MESH_VIEW: MeshViewState = {
  yawDeg: -35,
  pitchDeg: 24,
  zoom: 1,
  projection: 'perspective',
  mode: 'shaded',
};

export const MAX_RENDER_TRIANGLES = 60_000;

/** Normalized view-space light direction used for the two-sided Lambert term. */
const LIGHT_DIRECTION: Vec3 = normalize([-0.35, 0.55, 0.76]);
const NEAR_PLANE_FRACTION = 0.05;

export function resetView(): MeshViewState {
  return { ...DEFAULT_MESH_VIEW };
}

/** Initial view for a mesh. Bounds are accepted for future fit logic. */
export function viewForBounds(_bounds?: MeshBounds3 | null): MeshViewState {
  return { ...DEFAULT_MESH_VIEW };
}

function normalize(vector: Vec3): Vec3 {
  const length = Math.hypot(vector[0], vector[1], vector[2]);
  if (!(length > 1e-12)) return [0, 0, 1];
  return [vector[0] / length, vector[1] / length, vector[2] / length];
}

function cross(a: Vec3, b: Vec3): Vec3 {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}

export function rotatePoint(
  point: Vec3,
  center: Vec3,
  yawRad: number,
  pitchRad: number,
): Vec3 {
  const x = point[0] - center[0];
  const y = point[1] - center[1];
  const z = point[2] - center[2];
  const cy = Math.cos(yawRad);
  const sy = Math.sin(yawRad);
  const x1 = x * cy + z * sy;
  const z1 = -x * sy + z * cy;
  const cp = Math.cos(pitchRad);
  const sp = Math.sin(pitchRad);
  const y2 = y * cp - z1 * sp;
  const z2 = y * sp + z1 * cp;
  return [x1, y2, z2];
}

/** Shade factor in [0.28, 1] from a two-sided Lambert term. */
export function shadeFactor(viewNormal: Vec3): number {
  const n = normalize(viewNormal);
  const dot = Math.abs(n[0] * LIGHT_DIRECTION[0] + n[1] * LIGHT_DIRECTION[1] + n[2] * LIGHT_DIRECTION[2]);
  return Math.max(0, Math.min(1, 0.28 + 0.72 * dot));
}

export function shadeColor(shade: number): string {
  const clamped = Math.max(0, Math.min(1, shade));
  const r = Math.round(18 + 42 * clamped);
  const g = Math.round(70 + 140 * clamped);
  const b = Math.round(105 + 145 * clamped);
  return `rgb(${r}, ${g}, ${b})`;
}

/**
 * Project and shade a triangle mesh for one viewport. Triangles are culled only
 * when degenerate or behind the near plane (perspective) — never by winding, so
 * two-sided STL meshes render consistently. Output is sorted far-to-near.
 */
export function computeMeshGeometry(
  triangles: readonly Triangle3[],
  view: MeshViewState,
  width: number,
  height: number,
  maxTriangles: number = MAX_RENDER_TRIANGLES,
): MeshRenderGeometry | null {
  const bounds = meshBounds3(triangles);
  if (!bounds) return null;
  if (!(width > 0) || !(height > 0) || !Number.isFinite(width) || !Number.isFinite(height)) {
    throw new Error('Viewport width and height must be positive finite numbers.');
  }
  if (!(maxTriangles >= 0) || !Number.isFinite(maxTriangles)) {
    throw new Error('maxTriangles must be a non-negative finite number.');
  }

  const center = bounds.center;
  const maxSize = Math.max(bounds.size[0], bounds.size[1], bounds.size[2], 1e-9);
  const halfDiagonal = 0.5 * Math.hypot(bounds.size[0], bounds.size[1], bounds.size[2]);
  const baseScale = (Math.min(width, height) * 0.74) / maxSize;
  const yaw = (view.yawDeg * Math.PI) / 180;
  const pitch = (view.pitchDeg * Math.PI) / 180;
  const zoom = Number.isFinite(view.zoom) && view.zoom > 0 ? view.zoom : 1;
  const orthoScale = baseScale * zoom;
  const perspective = view.projection === 'perspective';
  // Placing the camera beyond the bounding sphere keeps every clipped mesh
  // vertex in front of the near plane for typical zooms.
  const cameraDistance = Math.max(maxSize * 2.6, halfDiagonal * 3.0);
  const nearPlane = Math.max(cameraDistance * NEAR_PLANE_FRACTION, 1e-6);
  const focalScale = orthoScale * cameraDistance;

  const rotated = new Array<Vec3>(3);
  const project = (local: Vec3): ProjectedPoint => {
    if (perspective) {
      const viewDepth = cameraDistance - local[2];
      const factor = focalScale / viewDepth;
      return {
        x: width / 2 + local[0] * factor,
        y: height / 2 - local[1] * factor,
        depth: viewDepth,
      };
    }
    return {
      x: width / 2 + local[0] * orthoScale,
      y: height / 2 - local[1] * orthoScale,
      depth: -local[2],
    };
  };

  const limit = Math.min(triangles.length, Math.floor(maxTriangles));
  const rendered: RenderableTriangle[] = [];
  let skippedDegenerate = 0;

  for (let index = 0; index < limit; index += 1) {
    const triangle = triangles[index];
    rotated[0] = rotatePoint(triangle.a, center, yaw, pitch);
    rotated[1] = rotatePoint(triangle.b, center, yaw, pitch);
    rotated[2] = rotatePoint(triangle.c, center, yaw, pitch);

    const edgeA: Vec3 = [
      rotated[1][0] - rotated[0][0],
      rotated[1][1] - rotated[0][1],
      rotated[1][2] - rotated[0][2],
    ];
    const edgeB: Vec3 = [
      rotated[2][0] - rotated[0][0],
      rotated[2][1] - rotated[0][1],
      rotated[2][2] - rotated[0][2],
    ];
    const normal = cross(edgeA, edgeB);
    const normalLength = Math.hypot(normal[0], normal[1], normal[2]);
    if (!(normalLength > 1e-12)) {
      skippedDegenerate += 1;
      continue;
    }

    if (perspective) {
      const z0 = rotated[0][2];
      const z1 = rotated[1][2];
      const z2 = rotated[2][2];
      if (cameraDistance - z0 <= nearPlane || cameraDistance - z1 <= nearPlane || cameraDistance - z2 <= nearPlane) {
        skippedDegenerate += 1;
        continue;
      }
    }

    const points: [ProjectedPoint, ProjectedPoint, ProjectedPoint] = [
      project(rotated[0]),
      project(rotated[1]),
      project(rotated[2]),
    ];
    if (
      !Number.isFinite(points[0].x) ||
      !Number.isFinite(points[0].y) ||
      !Number.isFinite(points[1].x) ||
      !Number.isFinite(points[1].y) ||
      !Number.isFinite(points[2].x) ||
      !Number.isFinite(points[2].y)
    ) {
      skippedDegenerate += 1;
      continue;
    }
    const shade = shadeFactor([normal[0] / normalLength, normal[1] / normalLength, normal[2] / normalLength]);
    rendered.push({
      points,
      depth: (points[0].depth + points[1].depth + points[2].depth) / 3,
      fill: shadeColor(shade),
      shade,
    });
  }

  rendered.sort((left, right) => right.depth - left.depth);

  return {
    triangles: rendered,
    bounds,
    totalTriangles: triangles.length,
    drawnTriangles: rendered.length,
    skippedDegenerate,
    truncated: Math.max(0, triangles.length - limit),
  };
}

/** Draw a computed mesh onto a Canvas 2D context at the logical viewport size. */
export function drawMeshGeometry(
  ctx: CanvasRenderingContext2D,
  geometry: MeshRenderGeometry | null,
  view: MeshViewState,
  width: number,
  height: number,
): void {
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = '#07101d';
  ctx.fillRect(0, 0, width, height);
  if (!geometry) return;

  if (view.mode === 'wireframe') {
    ctx.lineWidth = 0.55;
    geometry.triangles.forEach((triangle, index) => {
      ctx.beginPath();
      ctx.moveTo(triangle.points[0].x, triangle.points[0].y);
      ctx.lineTo(triangle.points[1].x, triangle.points[1].y);
      ctx.lineTo(triangle.points[2].x, triangle.points[2].y);
      ctx.closePath();
      ctx.strokeStyle = index % 2 === 0 ? '#00d4ff' : '#0066ff';
      ctx.stroke();
    });
    return;
  }

  ctx.lineJoin = 'round';
  for (const triangle of geometry.triangles) {
    ctx.beginPath();
    ctx.moveTo(triangle.points[0].x, triangle.points[0].y);
    ctx.lineTo(triangle.points[1].x, triangle.points[1].y);
    ctx.lineTo(triangle.points[2].x, triangle.points[2].y);
    ctx.closePath();
    ctx.fillStyle = triangle.fill;
    ctx.fill();
    ctx.strokeStyle = 'rgba(5, 12, 24, 0.55)';
    ctx.lineWidth = 0.4;
    ctx.stroke();
  }
}
