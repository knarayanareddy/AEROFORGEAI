// Deterministic Canvas-2D STL preview helpers.
//
// The viewer uses small excerpts of the Solidcraft render catalog as theme
// metadata (material name, lighting EV policy, quality preset and referenced
// capabilities). The shading itself is a deliberately simple two-sided
// Lambert + Blinn-Phong approximation. It is not a path tracer, a measured
// material model, or a geometry QA replacement.

import type { MeshBounds3, Triangle3, Vec3 } from './cadArtifacts';
import capabilitiesCatalog from '../assets/solidcraft/render-catalog/capabilities.json';
import lightingCatalog from '../assets/solidcraft/render-catalog/lighting.json';
import materialsCatalog from '../assets/solidcraft/render-catalog/materials.json';
import qualityPresetsCatalog from '../assets/solidcraft/render-catalog/quality-presets.json';

export type Rgb = readonly [number, number, number];

export interface CatalogMaterial {
  readonly id: string;
  readonly name: string;
  readonly description: string;
  readonly capability_requirements: readonly string[];
}

export interface CatalogLighting {
  readonly id: string;
  readonly name: string;
  readonly description: string;
  readonly contribution_policy: string;
  readonly capability_requirements: readonly string[];
}

export interface CatalogQualityPreset {
  readonly id: string;
  readonly name: string;
  readonly goal: string;
  readonly resolution: { readonly width: number; readonly height: number };
}

export interface CatalogCapability {
  readonly id: string;
  readonly name: string;
}

interface CatalogCollection<T> {
  readonly metadata: unknown;
  readonly items: readonly T[];
}

const materials = materialsCatalog as unknown as CatalogCollection<CatalogMaterial>;
const lighting = lightingCatalog as unknown as CatalogCollection<CatalogLighting>;
const qualityPresets = qualityPresetsCatalog as unknown as CatalogCollection<CatalogQualityPreset>;
const capabilities = capabilitiesCatalog as unknown as CatalogCollection<CatalogCapability>;

function itemById<T extends { id: string }>(items: readonly T[], id: string, label: string): T {
  const item = items.find((entry) => entry.id === id);
  if (!item) throw new Error(`Solidcraft render catalog ${label} item ${id} is missing.`);
  return item;
}

export interface ReferenceEvContributions {
  readonly key: number;
  readonly fill: number;
  readonly rim: number;
}

/**
 * Parse the reference EV policy text from a Solidcraft lighting record.
 * Example: "K 0, F -2 and R -0.5 reference EV" -> key 1, fill 0.25, rim 0.707.
 * Missing terms have zero contribution.
 */
export function parseReferenceEvContributions(policy: string): ReferenceEvContributions {
  const result = { key: 0, fill: 0, rim: 0 };
  const pattern = /\b([KFR])\s+([+-]?(?:\d+\.?\d*|\.\d+))/g;
  for (const match of policy.matchAll(pattern)) {
    const value = Number(match[2]);
    if (!Number.isFinite(value)) continue;
    const intensity = 2 ** value;
    if (match[1] === 'K') result.key = intensity;
    else if (match[1] === 'F') result.fill = intensity;
    else result.rim = intensity;
  }
  return result;
}

export interface StlLight {
  readonly id: 'key' | 'fill' | 'rim';
  readonly direction: Vec3;
  readonly color: Rgb;
  readonly intensity: number;
}

export interface StlViewerTheme {
  readonly id: string;
  readonly name: string;
  readonly materialId: string;
  readonly materialName: string;
  readonly materialDescription: string;
  readonly lightingId: string;
  readonly lightingName: string;
  readonly lightingDescription: string;
  readonly qualityPresetId: string;
  readonly qualityPresetName: string;
  readonly capabilityCount: number;
  readonly capabilityNames: readonly string[];
  readonly baseColor: Rgb;
  readonly metallic: number;
  readonly roughness: number;
  readonly specularStrength: number;
  readonly shininess: number;
  readonly ambientStrength: number;
  readonly rimStrength: number;
  readonly background: string;
  readonly edgeColor: Rgb;
  readonly edgeAlpha: number;
  readonly lights: readonly StlLight[];
}

interface ThemeRecipe {
  readonly id: string;
  readonly name: string;
  readonly materialId: string;
  readonly lightingId: string;
  readonly baseColor: Rgb;
  readonly metallic: number;
  readonly roughness: number;
  readonly specularStrength: number;
  readonly shininess: number;
  readonly ambientStrength: number;
  readonly rimStrength: number;
  readonly background: string;
  readonly edgeColor: Rgb;
  readonly edgeAlpha: number;
}

const KEY_DIRECTIONS: Record<string, { readonly key: Vec3; readonly fill: Vec3; readonly rim: Vec3 }> = {
  // Single side softbox: front-left key.
  'LUZ-001': { key: [-0.55, 0.46, 0.70], fill: [0.55, 0.25, 0.79], rim: [0, 0, 1] },
  // Balanced paired areas: symmetric front-left key and front-right fill at 45 degrees.
  'LUZ-002': { key: [-0.60, 0.26, 0.76], fill: [0.60, 0.26, 0.76], rim: [0, 0, 1] },
  // Three-point product: front-left key, front-right fill, high rear rim.
  'LUZ-003': { key: [-0.55, 0.56, 0.62], fill: [0.62, 0.18, 0.76], rim: [0.12, 0.78, -0.61] },
};

const KEY_COLOR: Rgb = [1.0, 0.96, 0.90];
const FILL_COLOR: Rgb = [0.74, 0.85, 1.0];
const RIM_COLOR: Rgb = [0.82, 0.93, 1.0];

const interactiveQualityPreset = itemById(qualityPresets.items, 'Q-001', 'quality preset');

function makeTheme(recipe: ThemeRecipe): StlViewerTheme {
  const material = itemById(materials.items, recipe.materialId, 'material');
  const light = itemById(lighting.items, recipe.lightingId, 'lighting');
  const ev = parseReferenceEvContributions(light.contribution_policy);
  const directions = KEY_DIRECTIONS[recipe.lightingId];
  if (!directions) throw new Error(`No viewer light directions for lighting item ${recipe.lightingId}.`);
  const keyDirection = normalizeVector(directions.key);
  const fillDirection = normalizeVector(directions.fill);
  const rimDirection = normalizeVector(directions.rim);
  if (!keyDirection || !fillDirection || !rimDirection) throw new Error('Viewer light direction is degenerate.');
  const capabilityIds = [...new Set([
    ...material.capability_requirements,
    ...light.capability_requirements,
  ])];
  const capabilityNames = capabilityIds.map((id) => itemById(capabilities.items, id, 'capability').name);
  return {
    id: recipe.id,
    name: recipe.name,
    materialId: material.id,
    materialName: material.name,
    materialDescription: material.description,
    lightingId: light.id,
    lightingName: light.name,
    lightingDescription: light.description,
    qualityPresetId: interactiveQualityPreset.id,
    qualityPresetName: interactiveQualityPreset.name,
    capabilityCount: capabilityIds.length,
    capabilityNames,
    baseColor: recipe.baseColor,
    metallic: recipe.metallic,
    roughness: recipe.roughness,
    specularStrength: recipe.specularStrength,
    shininess: recipe.shininess,
    ambientStrength: recipe.ambientStrength,
    rimStrength: recipe.rimStrength,
    background: recipe.background,
    edgeColor: recipe.edgeColor,
    edgeAlpha: recipe.edgeAlpha,
    lights: [
      { id: 'key', direction: keyDirection, color: KEY_COLOR, intensity: ev.key },
      { id: 'fill', direction: fillDirection, color: FILL_COLOR, intensity: ev.fill },
      { id: 'rim', direction: rimDirection, color: RIM_COLOR, intensity: ev.rim },
    ],
  };
}

export const STL_VIEWER_THEMES: readonly StlViewerTheme[] = Object.freeze([
  makeTheme({
    id: 'stainless-three-point',
    name: 'Stainless · three-point studio',
    materialId: 'MAT-001',
    lightingId: 'LUZ-003',
    baseColor: [0.72, 0.78, 0.86],
    metallic: 0.86,
    roughness: 0.18,
    specularStrength: 0.95,
    shininess: 96,
    ambientStrength: 0.22,
    rimStrength: 0.34,
    background: '#050b14',
    edgeColor: [0.86, 0.93, 1.0],
    edgeAlpha: 0.12,
  }),
  makeTheme({
    id: 'copper-softbox',
    name: 'Copper · single softbox',
    materialId: 'MAT-021',
    lightingId: 'LUZ-001',
    baseColor: [0.86, 0.45, 0.27],
    metallic: 0.82,
    roughness: 0.24,
    specularStrength: 0.90,
    shininess: 72,
    ambientStrength: 0.26,
    rimStrength: 0.16,
    background: '#0b0808',
    edgeColor: [1.0, 0.89, 0.77],
    edgeAlpha: 0.13,
  }),
  makeTheme({
    id: 'abs-paired-areas',
    name: 'ABS · balanced pair',
    materialId: 'MAT-041',
    lightingId: 'LUZ-002',
    baseColor: [0.30, 0.58, 0.76],
    metallic: 0.05,
    roughness: 0.52,
    specularStrength: 0.40,
    shininess: 32,
    ambientStrength: 0.26,
    rimStrength: 0.12,
    background: '#071018',
    edgeColor: [0.80, 0.92, 1.0],
    edgeAlpha: 0.14,
  }),
]);

export const SOLIDCRAFT_RENDER_CATALOG = Object.freeze({
  sourceCommit: 'd6788740ea3ed1576cd618538128109ee891b7ad',
  sourceUrl: 'https://github.com/tangency-labs/solidcraft',
  license: 'MIT OR Apache-2.0',
  materialIds: STL_VIEWER_THEMES.map((theme) => theme.materialId),
  lightingIds: STL_VIEWER_THEMES.map((theme) => theme.lightingId),
  qualityPresetId: interactiveQualityPreset.id,
  qualityPresetName: interactiveQualityPreset.name,
  interactiveResolution: interactiveQualityPreset.resolution,
  capabilityCount: capabilities.items.length,
});

export function getStlViewerTheme(id: string): StlViewerTheme {
  return STL_VIEWER_THEMES.find((theme) => theme.id === id) ?? STL_VIEWER_THEMES[0];
}

export interface StlViewAngles {
  readonly yawDeg: number;
  readonly pitchDeg: number;
  readonly zoom: number;
}

export const DEFAULT_STL_VIEW: StlViewAngles = Object.freeze({ yawDeg: -35, pitchDeg: 24, zoom: 1 });

export function clampStlView(view: StlViewAngles): StlViewAngles {
  const yawDeg = Number.isFinite(view.yawDeg) ? view.yawDeg : DEFAULT_STL_VIEW.yawDeg;
  const pitchDeg = Number.isFinite(view.pitchDeg)
    ? Math.max(-89, Math.min(89, view.pitchDeg))
    : DEFAULT_STL_VIEW.pitchDeg;
  const zoom = Number.isFinite(view.zoom) ? Math.max(0.25, Math.min(8, view.zoom)) : DEFAULT_STL_VIEW.zoom;
  return { yawDeg, pitchDeg, zoom };
}

export function normalizeVector(vector: Vec3): Vec3 | null {
  const [x, y, z] = vector;
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) return null;
  const length = Math.hypot(x, y, z);
  if (!(length > 1e-12)) return null;
  return [x / length, y / length, z / length];
}

export function faceNormal(triangle: Triangle3): Vec3 | null {
  const { a, b, c } = triangle;
  if (!a || !b || !c) return null;
  const ab: Vec3 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
  const ac: Vec3 = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
  return normalizeVector([
    ab[1] * ac[2] - ab[2] * ac[1],
    ab[2] * ac[0] - ab[0] * ac[2],
    ab[0] * ac[1] - ab[1] * ac[0],
  ]);
}

function rotateWithTrig(point: Vec3, center: Vec3, cy: number, sy: number, cp: number, sp: number): Vec3 {
  const x = point[0] - center[0];
  const y = point[1] - center[1];
  const z = point[2] - center[2];
  const x1 = x * cy + z * sy;
  const z1 = -x * sy + z * cy;
  const y2 = y * cp - z1 * sp;
  const z2 = y * sp + z1 * cp;
  return [x1, y2, z2];
}

function rotateVectorWithTrig(vector: Vec3, cy: number, sy: number, cp: number, sp: number): Vec3 {
  const x1 = vector[0] * cy + vector[2] * sy;
  const z1 = -vector[0] * sy + vector[2] * cy;
  const y2 = vector[1] * cp - z1 * sp;
  const z2 = vector[1] * sp + z1 * cp;
  return [x1, y2, z2];
}

export function rotatePoint(point: Vec3, center: Vec3, yawDeg: number, pitchDeg: number): Vec3 {
  const yaw = (yawDeg * Math.PI) / 180;
  const pitch = (pitchDeg * Math.PI) / 180;
  return rotateWithTrig(point, center, Math.cos(yaw), Math.sin(yaw), Math.cos(pitch), Math.sin(pitch));
}

export function rotateVector(vector: Vec3, yawDeg: number, pitchDeg: number): Vec3 {
  const yaw = (yawDeg * Math.PI) / 180;
  const pitch = (pitchDeg * Math.PI) / 180;
  return rotateVectorWithTrig(vector, Math.cos(yaw), Math.sin(yaw), Math.cos(pitch), Math.sin(pitch));
}

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

function mix(start: number, end: number, amount: number): number {
  return start + (end - start) * amount;
}

export function colorToCss(color: Vec3, alpha = 1): string {
  const r = Math.round(clamp01(color[0]) * 255);
  const g = Math.round(clamp01(color[1]) * 255);
  const b = Math.round(clamp01(color[2]) * 255);
  if (alpha >= 1) return `rgb(${r}, ${g}, ${b})`;
  return `rgba(${r}, ${g}, ${b}, ${clamp01(alpha).toFixed(3)})`;
}

const SKY_AMBIENT: Rgb = [0.68, 0.78, 0.92];
const GROUND_AMBIENT: Rgb = [0.10, 0.12, 0.16];

/**
 * Shade a face from a view-space normal. The normal is flipped toward the
 * camera for two-sided visibility, then lit by the theme's world-view lights.
 */
export function shadeNormal(normalView: Vec3, theme: StlViewerTheme): Rgb | null {
  const normalized = normalizeVector(normalView);
  if (!normalized) return null;
  const n: Vec3 = normalized[2] < 0
    ? [-normalized[0], -normalized[1], -normalized[2]]
    : normalized;

  const up = n[1] * 0.5 + 0.5;
  let diffuseR = mix(GROUND_AMBIENT[0], SKY_AMBIENT[0], up) * theme.ambientStrength;
  let diffuseG = mix(GROUND_AMBIENT[1], SKY_AMBIENT[1], up) * theme.ambientStrength;
  let diffuseB = mix(GROUND_AMBIENT[2], SKY_AMBIENT[2], up) * theme.ambientStrength;
  let specularR = 0;
  let specularG = 0;
  let specularB = 0;
  const specularScale = theme.specularStrength * (0.35 + 0.65 * theme.metallic);

  for (const light of theme.lights) {
    if (!(light.intensity > 0)) continue;
    const direction = normalizeVector(light.direction);
    if (!direction) continue;
    const ndotl = Math.max(0, n[0] * direction[0] + n[1] * direction[1] + n[2] * direction[2]);
    if (ndotl > 0) {
      const contribution = light.intensity * ndotl;
      diffuseR += light.color[0] * contribution;
      diffuseG += light.color[1] * contribution;
      diffuseB += light.color[2] * contribution;

      const half = normalizeVector([direction[0], direction[1], direction[2] + 1]);
      if (half && specularScale > 0) {
        const ndoth = Math.max(0, n[0] * half[0] + n[1] * half[1] + n[2] * half[2]);
        const specular = Math.pow(ndoth, theme.shininess) * light.intensity * specularScale;
        specularR += light.color[0] * specular;
        specularG += light.color[1] * specular;
        specularB += light.color[2] * specular;
      }
    }
  }

  const rimLight = theme.lights.find((light) => light.id === 'rim');
  const rimIntensity = rimLight?.intensity ?? 0;
  const fresnel = Math.pow(1 - Math.min(1, Math.max(0, n[2])), 3);
  const rimAmount = theme.rimStrength * rimIntensity * fresnel;
  const rimR = (rimLight?.color[0] ?? 0) * rimAmount;
  const rimG = (rimLight?.color[1] ?? 0) * rimAmount;
  const rimB = (rimLight?.color[2] ?? 0) * rimAmount;

  return [
    clamp01(theme.baseColor[0] * diffuseR + specularR + rimR),
    clamp01(theme.baseColor[1] * diffuseG + specularG + rimG),
    clamp01(theme.baseColor[2] * diffuseB + specularB + rimB),
  ];
}

export const MAX_PREVIEW_TRIANGLES = 8_000;

export interface PreparedStlMesh {
  readonly triangles: readonly Triangle3[];
  readonly bounds: MeshBounds3 | null;
  readonly totalTriangles: number;
  readonly validTriangles: number;
  readonly omittedByLimit: number;
  readonly skippedInvalid: number;
}

/** Deterministic bounded sampling that keeps coverage across the whole array. */
export function sampleEvenly<T>(items: readonly T[], maxCount: number): T[] {
  const limit = Math.max(0, Math.floor(maxCount));
  if (limit === 0 || items.length === 0) return [];
  if (items.length <= limit) return [...items];
  const sampled: T[] = [];
  for (let index = 0; index < limit; index += 1) {
    const sourceIndex = Math.min(
      items.length - 1,
      Math.floor(((index + 0.5) * items.length) / limit),
    );
    sampled.push(items[sourceIndex]);
  }
  return sampled;
}

export function boundsOfTriangles(triangles: readonly Triangle3[]): MeshBounds3 | null {
  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;
  let found = false;
  for (const triangle of triangles) {
    for (const point of [triangle.a, triangle.b, triangle.c]) {
      if (!point) continue;
      const [x, y, z] = point;
      if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) continue;
      found = true;
      minX = Math.min(minX, x);
      maxX = Math.max(maxX, x);
      minY = Math.min(minY, y);
      maxY = Math.max(maxY, y);
      minZ = Math.min(minZ, z);
      maxZ = Math.max(maxZ, z);
    }
  }
  if (!found) return null;
  return {
    min: [minX, minY, minZ],
    max: [maxX, maxY, maxZ],
    center: [(minX + maxX) / 2, (minY + maxY) / 2, (minZ + maxZ) / 2],
    size: [maxX - minX, maxY - minY, maxZ - minZ],
  };
}

/**
 * Validate and bound an STL triangle list before drawing. Non-finite and
 * degenerate triangles are counted and skipped. Bounds use every valid
 * triangle, while rendering uses a bounded deterministic sample.
 */
export function prepareStlMesh(
  triangles: readonly Triangle3[],
  maxTriangles: number = MAX_PREVIEW_TRIANGLES,
): PreparedStlMesh {
  const valid: Triangle3[] = [];
  let skippedInvalid = 0;
  for (const triangle of triangles) {
    if (!triangle || !triangle.a || !triangle.b || !triangle.c || !faceNormal(triangle)) {
      skippedInvalid += 1;
      continue;
    }
    valid.push(triangle);
  }
  const bounds = boundsOfTriangles(valid);
  const sampled = sampleEvenly(valid, maxTriangles);
  return {
    triangles: sampled,
    bounds,
    totalTriangles: triangles.length,
    validTriangles: valid.length,
    omittedByLimit: valid.length - sampled.length,
    skippedInvalid,
  };
}

export interface ProjectedPoint {
  readonly x: number;
  readonly y: number;
  readonly depth: number;
}

export interface ProjectedStlTriangle {
  readonly points: readonly [ProjectedPoint, ProjectedPoint, ProjectedPoint];
  readonly depth: number;
  readonly normal: Vec3;
}

export function projectStlTriangles(
  triangles: readonly Triangle3[],
  bounds: MeshBounds3 | null,
  view: StlViewAngles,
  width: number,
  height: number,
): ProjectedStlTriangle[] {
  if (!bounds || triangles.length === 0 || width <= 0 || height <= 0) return [];
  const safeView = clampStlView(view);
  const maxSize = Math.max(bounds.size[0], bounds.size[1], bounds.size[2], 1e-9);
  const scale = (Math.min(width, height) * 0.78 / maxSize) * safeView.zoom;
  const yaw = (safeView.yawDeg * Math.PI) / 180;
  const pitch = (safeView.pitchDeg * Math.PI) / 180;
  const cy = Math.cos(yaw);
  const sy = Math.sin(yaw);
  const cp = Math.cos(pitch);
  const sp = Math.sin(pitch);
  const project = (point: Vec3): ProjectedPoint => {
    const rotated = rotateWithTrig(point, bounds.center, cy, sy, cp, sp);
    return {
      x: width / 2 + rotated[0] * scale,
      y: height / 2 - rotated[1] * scale,
      depth: rotated[2],
    };
  };
  const projected: ProjectedStlTriangle[] = [];
  for (const triangle of triangles) {
    const normal = faceNormal(triangle);
    if (!normal) continue;
    const a = project(triangle.a);
    const b = project(triangle.b);
    const c = project(triangle.c);
    const normalView = rotateVectorWithTrig(normal, cy, sy, cp, sp);
    projected.push({
      points: [a, b, c],
      depth: (a.depth + b.depth + c.depth) / 3,
      normal: normalView,
    });
  }
  projected.sort((left, right) => left.depth - right.depth);
  return projected;
}
