import { describe, expect, it } from 'vitest';
import type { Triangle3, Vec3 } from './cadArtifacts';
import {
  DEFAULT_STL_VIEW,
  MAX_PREVIEW_TRIANGLES,
  SOLIDCRAFT_RENDER_CATALOG,
  STL_VIEWER_THEMES,
  boundsOfTriangles,
  clampStlView,
  colorToCss,
  faceNormal,
  getStlViewerTheme,
  normalizeVector,
  parseReferenceEvContributions,
  prepareStlMesh,
  projectStlTriangles,
  rotatePoint,
  rotateVector,
  sampleEvenly,
  shadeNormal,
} from './stlViewer';

const unitTriangle: Triangle3 = { a: [0, 0, 0], b: [1, 0, 0], c: [0, 1, 0] };

function luminance(color: Vec3): number {
  return color[0] * 0.2126 + color[1] * 0.7152 + color[2] * 0.0722;
}

describe('Solidcraft render catalog theme data', () => {
  it('uses real catalog entries from the pinned Solidcraft commit', () => {
    expect(SOLIDCRAFT_RENDER_CATALOG.sourceCommit).toBe('d6788740ea3ed1576cd618538128109ee891b7ad');
    expect(SOLIDCRAFT_RENDER_CATALOG.license).toBe('MIT OR Apache-2.0');
    expect(STL_VIEWER_THEMES.length).toBeGreaterThanOrEqual(3);
    expect(new Set(STL_VIEWER_THEMES.map((theme) => theme.id)).size).toBe(STL_VIEWER_THEMES.length);
    expect(SOLIDCRAFT_RENDER_CATALOG.materialIds).toEqual(['MAT-001', 'MAT-021', 'MAT-041']);
    expect(SOLIDCRAFT_RENDER_CATALOG.lightingIds).toEqual(['LUZ-003', 'LUZ-001', 'LUZ-002']);
    expect(SOLIDCRAFT_RENDER_CATALOG.qualityPresetId).toBe('Q-001');
    expect(SOLIDCRAFT_RENDER_CATALOG.qualityPresetName).toBe('Interactive Draft');
    expect(SOLIDCRAFT_RENDER_CATALOG.capabilityCount).toBeGreaterThan(0);
  });

  it('binds material and lighting names plus referenced capabilities to each preset', () => {
    const stainless = STL_VIEWER_THEMES[0];
    expect(stainless.materialName).toBe('Mirror-polished stainless steel');
    expect(stainless.lightingName).toBe('Three-point product');
    expect(stainless.capabilityNames).toContain('Global illumination by path tracing');
    expect(stainless.capabilityNames).toContain('OpenPBR-referenced layered appearance');
    expect(stainless.qualityPresetId).toBe('Q-001');
    const copper = getStlViewerTheme('copper-softbox');
    expect(copper.materialId).toBe('MAT-021');
    expect(copper.lightingName).toBe('Single side softbox');
    expect(copper.baseColor[0]).toBeGreaterThan(copper.baseColor[2]);
    expect(getStlViewerTheme('missing-theme').id).toBe(STL_VIEWER_THEMES[0].id);
  });

  it('derives relative light intensities from catalog reference EV policies', () => {
    expect(parseReferenceEvContributions('K 0, F -2 and R -0.5 reference EV')).toEqual({
      key: 1,
      fill: 0.25,
      rim: 2 ** -0.5,
    });
    expect(parseReferenceEvContributions('K 0 and F -1 reference EV')).toEqual({ key: 1, fill: 0.5, rim: 0 });
    expect(parseReferenceEvContributions('K 0 reference EV; card contributes only reflected energy')).toEqual({ key: 1, fill: 0, rim: 0 });
    expect(parseReferenceEvContributions('no numeric terms')).toEqual({ key: 0, fill: 0, rim: 0 });

    const stainless = STL_VIEWER_THEMES[0];
    expect(stainless.lights.map((light) => [light.id, light.intensity])).toEqual([
      ['key', 1],
      ['fill', 0.25],
      ['rim', 2 ** -0.5],
    ]);
    const copper = getStlViewerTheme('copper-softbox');
    expect(copper.lights.find((light) => light.id === 'fill')?.intensity).toBe(0);
  });
});

describe('STL view vector and shading helpers', () => {
  it('computes normalized face normals and rejects degenerate or non-finite faces', () => {
    expect(faceNormal(unitTriangle)).toEqual([0, 0, 1]);
    expect(faceNormal({ a: [0, 0, 0], b: [2, 0, 0], c: [0, 2, 0] })).toEqual([0, 0, 1]);
    expect(faceNormal({ a: [0, 0, 0], b: [1, 0, 0], c: [2, 0, 0] })).toBeNull();
    expect(faceNormal({ a: [0, 0, 0], b: [1, 0, 0], c: [0, 0, 0] })).toBeNull();
    expect(faceNormal({ a: [Number.NaN, 0, 0], b: [1, 0, 0], c: [0, 1, 0] })).toBeNull();
    expect(normalizeVector([0, 0, 0])).toBeNull();
    expect(normalizeVector([Infinity, 0, 0])).toBeNull();
  });

  it('rotates points and vectors consistently', () => {
    expect(rotatePoint([1, 0, 0], [0, 0, 0], 90, 0)[0]).toBeCloseTo(0);
    expect(rotatePoint([1, 0, 0], [0, 0, 0], 90, 0)[2]).toBeCloseTo(-1);
    expect(rotateVector([0, 0, 1], 90, 0)[0]).toBeCloseTo(1);
    expect(rotateVector([0, 0, 1], 90, 0)[2]).toBeCloseTo(0);
  });

  it('shades front and back faces two-sided and responds to the key light', () => {
    const theme = STL_VIEWER_THEMES[0];
    expect(shadeNormal([0, 0, 0], theme)).toBeNull();
    expect(shadeNormal([Number.NaN, 0, 0], theme)).toBeNull();
    const front = shadeNormal([0, 0, 1], theme);
    const back = shadeNormal([0, 0, -1], theme);
    expect(front).not.toBeNull();
    expect(back).toEqual(front);

    const key = theme.lights.find((light) => light.id === 'key');
    expect(key).toBeDefined();
    const towardKey = normalizeVector(key!.direction);
    expect(towardKey).not.toBeNull();
    const lit = shadeNormal(towardKey!, theme);
    const away = shadeNormal([-towardKey![0], -towardKey![1], Math.abs(towardKey![2])], theme);
    expect(lit).not.toBeNull();
    expect(away).not.toBeNull();
    expect(luminance(lit!)).toBeGreaterThan(luminance(away!));
    for (const channel of lit!) {
      expect(Number.isFinite(channel)).toBe(true);
      expect(channel).toBeGreaterThanOrEqual(0);
      expect(channel).toBeLessThanOrEqual(1);
    }

    const copper = getStlViewerTheme('copper-softbox');
    expect(shadeNormal([0, 0, 1], theme)).not.toEqual(shadeNormal([0, 0, 1], copper));
    expect(colorToCss([0.2, 0.4, 0.8], 0.5)).toBe('rgba(51, 102, 204, 0.500)');
    expect(colorToCss([0.2, 0.4, 0.8])).toBe('rgb(51, 102, 204)');
  });

  it('clamps view angles and zoom for finite interactive input', () => {
    expect(clampStlView({ yawDeg: 190, pitchDeg: 100, zoom: 20 })).toEqual({ yawDeg: 190, pitchDeg: 89, zoom: 8 });
    expect(clampStlView({ yawDeg: -190, pitchDeg: -100, zoom: 0.01 })).toEqual({ yawDeg: -190, pitchDeg: -89, zoom: 0.25 });
    expect(clampStlView({ yawDeg: Number.NaN, pitchDeg: Number.NaN, zoom: Number.NaN })).toEqual(DEFAULT_STL_VIEW);
  });
});

describe('STL mesh bounds, bounded sampling and projection', () => {
  it('samples evenly and deterministically across the whole array', () => {
    expect(sampleEvenly([0, 1, 2, 3, 4, 5, 6, 7, 8, 9], 4)).toEqual([1, 3, 6, 8]);
    expect(sampleEvenly([0, 1, 2], 5)).toEqual([0, 1, 2]);
    expect(sampleEvenly([0, 1, 2], 0)).toEqual([]);
    expect(sampleEvenly([], 4)).toEqual([]);
    expect(sampleEvenly([0, 1, 2, 3, 4], 2)).toEqual([1, 3]);
  });

  it('computes bounds from finite points and skips invalid faces before sampling', () => {
    const valid = { a: [0, 0, 0] as Vec3, b: [2, 0, 0] as Vec3, c: [0, 1, 0] as Vec3 };
    const degenerate = { a: [0, 0, 0] as Vec3, b: [1, 0, 0] as Vec3, c: [2, 0, 0] as Vec3 };
    const nonFinite = { a: [Number.NaN, 0, 0] as Vec3, b: [1, 0, 0] as Vec3, c: [0, 1, 0] as Vec3 };
    const prepared = prepareStlMesh([valid, degenerate, nonFinite]);
    expect(prepared.totalTriangles).toBe(3);
    expect(prepared.validTriangles).toBe(1);
    expect(prepared.skippedInvalid).toBe(2);
    expect(prepared.omittedByLimit).toBe(0);
    expect(prepared.bounds).toEqual({
      min: [0, 0, 0],
      max: [2, 1, 0],
      center: [1, 0.5, 0],
      size: [2, 1, 0],
    });
    expect(prepared.triangles).toHaveLength(1);
    const allNonFinite = { a: [Number.NaN, 0, 0] as Vec3, b: [Number.POSITIVE_INFINITY, 1, 0] as Vec3, c: [Number.NEGATIVE_INFINITY, 1, 0] as Vec3 };
    expect(boundsOfTriangles([allNonFinite])).toBeNull();
    expect(boundsOfTriangles([])).toBeNull();

    const allInvalid = prepareStlMesh([degenerate, nonFinite]);
    expect(allInvalid.bounds).toBeNull();
    expect(allInvalid.triangles).toEqual([]);
    expect(allInvalid.skippedInvalid).toBe(2);
  });

  it('bounds huge meshes but keeps bounds across every valid triangle', () => {
    const triangles: Triangle3[] = Array.from({ length: 10 }, (_, index) => ({
      a: [index, 0, 0],
      b: [index + 1, 0, 0],
      c: [index, 1, 1],
    }));
    const prepared = prepareStlMesh(triangles, 4);
    expect(prepared.totalTriangles).toBe(10);
    expect(prepared.validTriangles).toBe(10);
    expect(prepared.omittedByLimit).toBe(6);
    expect(prepared.skippedInvalid).toBe(0);
    expect(prepared.triangles).toHaveLength(4);
    expect(prepared.bounds?.size).toEqual([10, 1, 1]);
    expect(prepared.triangles[0].a[0]).toBe(1);
    expect(prepared.triangles[3].a[0]).toBe(8);
  });

  it('projects centered triangles, applies zoom, and sorts far-to-near', () => {
    const bounds = boundsOfTriangles([unitTriangle]);
    expect(bounds).not.toBeNull();
    const view = { yawDeg: 0, pitchDeg: 0, zoom: 1 };
    const projected = projectStlTriangles([unitTriangle], bounds, view, 200, 200);
    expect(projected).toHaveLength(1);
    const [a, b, c] = projected[0].points;
    expect(a.x).toBeCloseTo(22);
    expect(a.y).toBeCloseTo(178);
    expect(b.x).toBeCloseTo(178);
    expect(b.y).toBeCloseTo(178);
    expect(c.x).toBeCloseTo(22);
    expect(c.y).toBeCloseTo(22);
    expect(Math.hypot(...projected[0].normal)).toBeCloseTo(1);

    const zoomed = projectStlTriangles([unitTriangle], bounds, { ...view, zoom: 2 }, 200, 200);
    expect(zoomed[0].points[0].x).toBeCloseTo(100 + (22 - 100) * 2);

    const nearTriangle: Triangle3 = { a: [0, 0, 1], b: [1, 0, 1], c: [0, 1, 1] };
    const farTriangle: Triangle3 = { a: [0, 0, -1], b: [1, 0, -1], c: [0, 1, -1] };
    const depthBounds = boundsOfTriangles([nearTriangle, farTriangle]);
    const sorted = projectStlTriangles([nearTriangle, farTriangle], depthBounds, view, 200, 200);
    expect(sorted).toHaveLength(2);
    expect(sorted[0].depth).toBeLessThan(sorted[1].depth);
    expect(sorted[0].points[0].depth).toBeLessThan(0);
    expect(sorted[1].points[0].depth).toBeGreaterThan(0);
    expect(projectStlTriangles([], bounds, view, 200, 200)).toEqual([]);
    expect(projectStlTriangles([unitTriangle], null, view, 200, 200)).toEqual([]);
  });

  it('keeps the default preview bound explicit', () => {
    expect(MAX_PREVIEW_TRIANGLES).toBe(8000);
  });
});
