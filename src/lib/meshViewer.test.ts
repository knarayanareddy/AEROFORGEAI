import { describe, expect, it, vi } from 'vitest';
import type { Triangle3, Vec3 } from './cadArtifacts';
import {
  DEFAULT_MESH_VIEW,
  MAX_RENDER_TRIANGLES,
  computeMeshGeometry,
  drawMeshGeometry,
  resetView,
  rotatePoint,
  shadeColor,
  shadeFactor,
  viewForBounds,
  type MeshViewState,
} from './meshViewer';

const WIDTH = 420;
const HEIGHT = 300;

function cube(size = 1): Triangle3[] {
  const s = size;
  const p: Vec3[] = [
    [0, 0, 0],
    [s, 0, 0],
    [s, s, 0],
    [0, s, 0],
    [0, 0, s],
    [s, 0, s],
    [s, s, s],
    [0, s, s],
  ];
  const faces: Array<[number, number, number]> = [
    [0, 1, 2], [0, 2, 3],
    [4, 6, 5], [4, 7, 6],
    [0, 4, 5], [0, 5, 1],
    [1, 5, 6], [1, 6, 2],
    [2, 6, 7], [2, 7, 3],
    [3, 7, 4], [3, 4, 0],
  ];
  return faces.map(([a, b, c]) => ({ a: p[a], b: p[b], c: p[c] }));
}

const VIEW: MeshViewState = { ...DEFAULT_MESH_VIEW, yawDeg: 0, pitchDeg: 0 };

describe('meshViewer', () => {
  it('exposes stable default/reset views', () => {
    expect(resetView()).toEqual(DEFAULT_MESH_VIEW);
    expect(resetView()).not.toBe(DEFAULT_MESH_VIEW);
    expect(viewForBounds(null)).toEqual(DEFAULT_MESH_VIEW);
    expect(DEFAULT_MESH_VIEW.projection).toBe('perspective');
    expect(DEFAULT_MESH_VIEW.mode).toBe('shaded');
  });

  it('returns null for empty meshes and validates viewport size', () => {
    expect(computeMeshGeometry([], VIEW, WIDTH, HEIGHT)).toBeNull();
    const mesh = cube();
    expect(() => computeMeshGeometry(mesh, VIEW, 0, HEIGHT)).toThrow(/Viewport/);
    expect(() => computeMeshGeometry(mesh, VIEW, WIDTH, Number.NaN)).toThrow(/Viewport/);
    expect(() => computeMeshGeometry(mesh, VIEW, WIDTH, HEIGHT, -1)).toThrow(/maxTriangles/);
  });

  it('projects, shades, and depth-sorts deterministically', () => {
    const mesh = cube();
    const first = computeMeshGeometry(mesh, VIEW, WIDTH, HEIGHT);
    const second = computeMeshGeometry(mesh, VIEW, WIDTH, HEIGHT);
    expect(first).not.toBeNull();
    expect(JSON.stringify(first)).toBe(JSON.stringify(second));
    if (!first) return;
    expect(first.totalTriangles).toBe(12);
    expect(first.drawnTriangles).toBe(12);
    expect(first.truncated).toBe(0);
    expect(first.skippedDegenerate).toBe(0);
    expect(first.bounds.size).toEqual([1, 1, 1]);
    expect(first.triangles[0].depth).toBeGreaterThanOrEqual(first.triangles[first.triangles.length - 1].depth);
    for (const triangle of first.triangles) {
      expect(triangle.fill).toMatch(/^rgb\(\d+, \d+, \d+\)$/);
      expect(triangle.shade).toBeGreaterThanOrEqual(0.28);
      expect(triangle.shade).toBeLessThanOrEqual(1);
      for (const point of triangle.points) {
        expect(Number.isFinite(point.x)).toBe(true);
        expect(Number.isFinite(point.y)).toBe(true);
        expect(Number.isFinite(point.depth)).toBe(true);
      }
    }
  });

  it('skips degenerate triangles without producing NaN', () => {
    const valid: Triangle3 = { a: [0, 0, 0], b: [1, 0, 0], c: [0, 1, 0] };
    const collinear: Triangle3 = { a: [0, 0, 0], b: [1, 0, 0], c: [2, 0, 0] };
    const geometry = computeMeshGeometry([valid, collinear], VIEW, WIDTH, HEIGHT);
    expect(geometry).not.toBeNull();
    if (!geometry) return;
    expect(geometry.totalTriangles).toBe(2);
    expect(geometry.drawnTriangles).toBe(1);
    expect(geometry.skippedDegenerate).toBe(1);
  });

  it('caps rendered triangles and reports omissions', () => {
    const mesh = cube();
    const geometry = computeMeshGeometry(mesh, VIEW, WIDTH, HEIGHT, 5);
    expect(geometry).not.toBeNull();
    if (!geometry) return;
    expect(geometry.totalTriangles).toBe(12);
    expect(geometry.drawnTriangles).toBe(5);
    expect(geometry.truncated).toBe(7);
    expect(MAX_RENDER_TRIANGLES).toBeGreaterThan(10_000);
  });

  it('uses a two-sided Lambert shade and distinct colors', () => {
    const xyShade = shadeFactor([0, 0, 1]);
    const xzShade = shadeFactor([0, 1, 0]);
    expect(xyShade).not.toBeCloseTo(xzShade, 3);
    expect(shadeFactor([0, 0, 1])).toBe(shadeFactor([0, 0, -1]));
    expect(shadeColor(xyShade)).not.toBe(shadeColor(xzShade));
    expect(shadeColor(0)).toBe('rgb(18, 70, 105)');
    expect(shadeColor(1)).toBe('rgb(60, 210, 250)');
  });

  it('diverges between perspective and orthographic projection', () => {
    const triangle: Triangle3 = { a: [-1, -1, -1], b: [1, -1, 1], c: [-1, 1, 1] };
    const perspective = computeMeshGeometry([triangle], { ...VIEW, projection: 'perspective' }, WIDTH, HEIGHT);
    const orthographic = computeMeshGeometry([triangle], { ...VIEW, projection: 'orthographic' }, WIDTH, HEIGHT);
    expect(perspective).not.toBeNull();
    expect(orthographic).not.toBeNull();
    if (!perspective || !orthographic) return;
    const xs = (geometry: typeof perspective) =>
      geometry.triangles.flatMap((item) => item.points.map((point) => point.x));
    const span = (geometry: typeof perspective) => Math.max(...xs(geometry)) - Math.min(...xs(geometry));
    // Nearer vertices expand more than far vertices under perspective, so the
    // projected span is wider than the orthographic span for this depth-split mesh.
    expect(span(perspective)).toBeGreaterThan(span(orthographic));
    expect(JSON.stringify(perspective)).not.toBe(JSON.stringify(orthographic));
  });

  it('responds to zoom, yaw, and pitch changes', () => {
    const triangle: Triangle3 = { a: [0, 0, 0], b: [1, 0, 0], c: [0, 1, 0] };
    const base = computeMeshGeometry([triangle], { ...VIEW, projection: 'orthographic' }, WIDTH, HEIGHT);
    const zoomed = computeMeshGeometry([triangle], { ...VIEW, projection: 'orthographic', zoom: 2 }, WIDTH, HEIGHT);
    const yawed = computeMeshGeometry([triangle], { ...VIEW, yawDeg: 60 }, WIDTH, HEIGHT);
    expect(base).not.toBeNull();
    expect(zoomed).not.toBeNull();
    expect(yawed).not.toBeNull();
    if (!base || !zoomed || !yawed) return;
    const xs = (geometry: typeof base) => geometry.triangles.flatMap((item) => item.points.map((point) => point.x));
    const baseSpan = Math.max(...xs(base)) - Math.min(...xs(base));
    const zoomSpan = Math.max(...xs(zoomed)) - Math.min(...xs(zoomed));
    expect(zoomSpan).toBeCloseTo(baseSpan * 2, 5);
    expect(JSON.stringify(yawed)).not.toBe(JSON.stringify(base));
    expect(rotatePoint([1, 0, 0], [0, 0, 0], Math.PI / 2, 0)[0]).toBeCloseTo(0, 9);
  });

  it('draws shaded and wireframe modes with a background', () => {
    const mesh = cube();
    const geometry = computeMeshGeometry(mesh, VIEW, WIDTH, HEIGHT);
    expect(geometry).not.toBeNull();
    if (!geometry) return;

    const makeCtx = () => ({
      clearRect: vi.fn(),
      fillRect: vi.fn(),
      beginPath: vi.fn(),
      moveTo: vi.fn(),
      lineTo: vi.fn(),
      closePath: vi.fn(),
      fill: vi.fn(),
      stroke: vi.fn(),
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      lineJoin: 'miter',
    });
    const shadedCtx = makeCtx();
    drawMeshGeometry(shadedCtx as unknown as CanvasRenderingContext2D, geometry, VIEW, WIDTH, HEIGHT);
    expect(shadedCtx.fillRect).toHaveBeenCalledWith(0, 0, WIDTH, HEIGHT);
    expect(shadedCtx.beginPath).toHaveBeenCalledTimes(geometry.triangles.length);
    expect(shadedCtx.fill).toHaveBeenCalledTimes(geometry.triangles.length);
    expect(shadedCtx.stroke).toHaveBeenCalledTimes(geometry.triangles.length);

    const wireCtx = makeCtx();
    drawMeshGeometry(
      wireCtx as unknown as CanvasRenderingContext2D,
      geometry,
      { ...VIEW, mode: 'wireframe' },
      WIDTH,
      HEIGHT,
    );
    expect(wireCtx.stroke).toHaveBeenCalledTimes(geometry.triangles.length);
    expect(wireCtx.fill).not.toHaveBeenCalled();
  });
});
