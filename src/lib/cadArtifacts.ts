// Minimal STL parser used for the real CAD job geometry preview.
//
// Supports binary STL and ASCII STL without external libraries. The preview
// is intentionally a wireframe; it does not replace the manifest QA report.

export type Vec3 = readonly [number, number, number];

export interface Triangle3 {
  a: Vec3;
  b: Vec3;
  c: Vec3;
}

export interface ParsedStl {
  format: 'binary' | 'ascii';
  triangles: Triangle3[];
}

export interface MeshBounds3 {
  min: Vec3;
  max: Vec3;
  center: Vec3;
  size: Vec3;
}

const MAX_TRIANGLES = 250_000;

function vector(values: readonly number[], index: number): Vec3 | null {
  const x = values[index];
  const y = values[index + 1];
  const z = values[index + 2];
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) return null;
  return [x, y, z];
}

function parseBinaryStl(buffer: ArrayBuffer): ParsedStl {
  if (buffer.byteLength < 84) throw new Error('Binary STL is too short.');
  const view = new DataView(buffer);
  const count = view.getUint32(80, true);
  if (count === 0) throw new Error('STL contains no triangles.');
  if (count > MAX_TRIANGLES) throw new Error(`STL has too many triangles (${count}); preview limit is ${MAX_TRIANGLES}.`);
  const expectedSize = 84 + count * 50;
  if (expectedSize > buffer.byteLength) throw new Error('Binary STL is truncated.');
  const triangles: Triangle3[] = [];
  for (let index = 0; index < count; index += 1) {
    const base = 84 + index * 50 + 12;
    const a = vector([view.getFloat32(base, true), view.getFloat32(base + 4, true), view.getFloat32(base + 8, true)], 0);
    const b = vector([view.getFloat32(base + 12, true), view.getFloat32(base + 16, true), view.getFloat32(base + 20, true)], 0);
    const c = vector([view.getFloat32(base + 24, true), view.getFloat32(base + 28, true), view.getFloat32(base + 32, true)], 0);
    if (!a || !b || !c) throw new Error(`Binary STL triangle ${index} has a non-finite coordinate.`);
    triangles.push({ a, b, c });
  }
  return { format: 'binary', triangles };
}

function parseAsciiStl(text: string): ParsedStl {
  const vertices: Vec3[] = [];
  const pattern = /vertex\s+([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s+([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s+([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)/g;
  for (const match of text.matchAll(pattern)) {
    const x = Number(match[1]);
    const y = Number(match[2]);
    const z = Number(match[3]);
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
      throw new Error('ASCII STL contains a non-finite vertex.');
    }
    vertices.push([x, y, z]);
  }
  if (vertices.length === 0) throw new Error('ASCII STL contains no vertices.');
  if (vertices.length % 3 !== 0) throw new Error('ASCII STL vertex count is not a multiple of three.');
  const count = vertices.length / 3;
  if (count > MAX_TRIANGLES) throw new Error(`STL has too many triangles (${count}); preview limit is ${MAX_TRIANGLES}.`);
  const triangles: Triangle3[] = [];
  for (let index = 0; index < count; index += 1) {
    triangles.push({
      a: vertices[index * 3],
      b: vertices[index * 3 + 1],
      c: vertices[index * 3 + 2],
    });
  }
  return { format: 'ascii', triangles };
}

export function parseStl(input: ArrayBuffer | Uint8Array): ParsedStl {
  const buffer = input instanceof Uint8Array
    ? input.buffer.slice(input.byteOffset, input.byteOffset + input.byteLength)
    : input;
  if (!(buffer instanceof ArrayBuffer)) throw new Error('STL input must be bytes.');
  // Some binary exporters begin with "solid"; prefer binary when the declared
  // triangle count exactly matches the file length.
  if (buffer.byteLength >= 84) {
    const view = new DataView(buffer);
    const count = view.getUint32(80, true);
    if (count > 0 && count <= MAX_TRIANGLES && 84 + count * 50 === buffer.byteLength) {
      return parseBinaryStl(buffer);
    }
  }
  const text = new TextDecoder().decode(buffer);
  if (/^\s*solid\b/i.test(text) && /facet\b/i.test(text) && /vertex\b/i.test(text)) {
    return parseAsciiStl(text);
  }
  if (buffer.byteLength >= 84) return parseBinaryStl(buffer);
  throw new Error('Unrecognised STL format.');
}

export function meshBounds3(triangles: readonly Triangle3[]): MeshBounds3 | null {
  if (triangles.length === 0) return null;
  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;
  for (const triangle of triangles) {
    for (const point of [triangle.a, triangle.b, triangle.c]) {
      minX = Math.min(minX, point[0]);
      maxX = Math.max(maxX, point[0]);
      minY = Math.min(minY, point[1]);
      maxY = Math.max(maxY, point[1]);
      minZ = Math.min(minZ, point[2]);
      maxZ = Math.max(maxZ, point[2]);
    }
  }
  return {
    min: [minX, minY, minZ],
    max: [maxX, maxY, maxZ],
    center: [(minX + maxX) / 2, (minY + maxY) / 2, (minZ + maxZ) / 2],
    size: [maxX - minX, maxY - minY, maxZ - minZ],
  };
}
