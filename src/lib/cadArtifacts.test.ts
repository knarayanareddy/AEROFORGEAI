import { describe, expect, it } from 'vitest';
import { meshBounds3, parseStl } from './cadArtifacts';

function binaryStl(triangles: Array<[[number, number, number], [number, number, number], [number, number, number]]>): ArrayBuffer {
  const buffer = new ArrayBuffer(84 + triangles.length * 50);
  const view = new DataView(buffer);
  view.setUint32(80, triangles.length, true);
  triangles.forEach((vertices, triangleIndex) => {
    const base = 84 + triangleIndex * 50 + 12;
    vertices.forEach((vertex, vertexIndex) => {
      vertex.forEach((coordinate, axis) => {
        view.setFloat32(base + vertexIndex * 12 + axis * 4, coordinate, true);
      });
    });
  });
  return buffer;
}

describe('STL parser', () => {
  it('parses binary STL triangles and computes bounds', () => {
    const data = binaryStl([[[0, 0, 0], [10, 0, 0], [0, 20, 5]]]);
    const parsed = parseStl(data);
    expect(parsed.format).toBe('binary');
    expect(parsed.triangles).toHaveLength(1);
    expect(parsed.triangles[0].b).toEqual([10, 0, 0]);
    expect(meshBounds3(parsed.triangles)).toEqual({
      min: [0, 0, 0],
      max: [10, 20, 5],
      center: [5, 10, 2.5],
      size: [10, 20, 5],
    });
  });

  it('parses binary STL even when the header starts with solid', () => {
    const buffer = binaryStl([[[0, 0, 0], [1, 0, 0], [0, 1, 0]]]);
    new Uint8Array(buffer).set(new TextEncoder().encode('solid binary'), 0);
    expect(parseStl(buffer).format).toBe('binary');
  });

  it('parses ASCII STL with scientific notation', () => {
    const ascii = `solid part
facet normal 0 0 1
 outer loop
  vertex 0 0 0
  vertex 1e1 0 0
  vertex 0 2.5 0
 endloop
endfacet
endsolid part
`;
    const parsed = parseStl(new TextEncoder().encode(ascii));
    expect(parsed.format).toBe('ascii');
    expect(parsed.triangles).toHaveLength(1);
    expect(parsed.triangles[0].b).toEqual([10, 0, 0]);
    expect(parsed.triangles[0].c).toEqual([0, 2.5, 0]);
  });

  it('rejects empty, truncated, and non-finite inputs', () => {
    expect(() => parseStl(new ArrayBuffer(10))).toThrow();
    expect(() => parseStl(new ArrayBuffer(84))).toThrow(/no triangles/);
    const broken = binaryStl([[[0, 0, 0], [1, 0, 0], [0, 1, 0]]]);
    expect(() => parseStl(broken.slice(0, 100))).toThrow(/truncated/);
    expect(() => parseStl(new TextEncoder().encode('solid x\nfacet\nvertex NaN 0 0\n'))).toThrow();
  });

  it('returns null bounds for no triangles', () => {
    expect(meshBounds3([])).toBeNull();
  });
});
