import { describe, expect, it, vi } from 'vitest';
import {
  OPEN_SCAD_EXAMPLES,
  OPEN_SCAD_SOURCE_LIMIT_BYTES,
  compileOpenScad,
  type OpenScadRunner,
} from './openScadEngine';

function binaryStl(triangles: Array<[[number, number, number], [number, number, number], [number, number, number]]>): Uint8Array {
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
  return new Uint8Array(buffer);
}

const ONE_TRIANGLE = binaryStl([[[0, 0, 0], [40, 0, 0], [0, 30, 10]]]);

function runnerReturning(stl: Uint8Array, extra?: Partial<{ stdout: string[]; stderr: string[] }>): OpenScadRunner {
  return vi.fn(async () => ({ stl, stdout: extra?.stdout ?? [], stderr: extra?.stderr ?? [] }));
}

describe('OpenSCAD browser engine', () => {
  it('ships deterministic cube, bracket, and flange examples without external includes', () => {
    expect(OPEN_SCAD_EXAMPLES.map((example) => example.id)).toEqual(['cube', 'bracket', 'flange']);
    for (const example of OPEN_SCAD_EXAMPLES) {
      expect(example.source).toMatch(/cube\(|cylinder\(/);
      expect(example.source).not.toMatch(/^\s*(include|use)\s*</m);
    }
    expect(OPEN_SCAD_EXAMPLES[0].source).toContain('cube(');
    expect(OPEN_SCAD_EXAMPLES[1].source).toContain('difference()');
    expect(OPEN_SCAD_EXAMPLES[2].source).toContain('for (a =');
  });

  it('compiles worker STL output and returns finite triangles and bounds', async () => {
    const runner = runnerReturning(ONE_TRIANGLE, { stdout: ['Geometries in cache: 1'] });
    const result = await compileOpenScad('cube([40, 30, 10]);', { runner, wasmBaseUrl: 'https://example.test/vendor/cadam/' });
    expect(result.format).toBe('binary');
    expect(result.triangleCount).toBe(1);
    expect(result.byteLength).toBe(ONE_TRIANGLE.byteLength);
    expect(result.bounds.size).toEqual([40, 30, 10]);
    expect(result.stdout).toEqual(['Geometries in cache: 1']);
    expect(runner).toHaveBeenCalledWith(expect.objectContaining({
      code: 'cube([40, 30, 10]);',
      wasmBaseUrl: 'https://example.test/vendor/cadam/',
      maxOutputBytes: 64 * 1024 * 1024,
    }));
  });

  it('rejects blank and oversized source before starting a worker', async () => {
    const runner = runnerReturning(ONE_TRIANGLE);
    await expect(compileOpenScad('   ', { runner })).rejects.toThrow(/Enter OpenSCAD source/);
    await expect(compileOpenScad('a'.repeat(OPEN_SCAD_SOURCE_LIMIT_BYTES + 1), { runner })).rejects.toThrow(/limit/);
    expect(runner).not.toHaveBeenCalled();
  });

  it('rejects empty, non-finite, truncated, and oversized STL output', async () => {
    await expect(compileOpenScad('cube(1);', { runner: runnerReturning(new Uint8Array()) })).rejects.toThrow(/empty STL/);

    const nonFinite = binaryStl([[[0, 0, 0], [1, 0, 0], [0, 1, 0]]]);
    const view = new DataView(nonFinite.buffer);
    view.setFloat32(84 + 12, Number.NaN, true);
    await expect(compileOpenScad('cube(1);', { runner: runnerReturning(nonFinite) })).rejects.toThrow(/not a valid STL/);

    await expect(compileOpenScad('cube(1);', { runner: runnerReturning(ONE_TRIANGLE.slice(0, 80)) })).rejects.toThrow(/not a valid STL/);
    await expect(compileOpenScad('cube(1);', { runner: runnerReturning(ONE_TRIANGLE), maxOutputBytes: 10 })).rejects.toThrow(/limit/);
    await expect(compileOpenScad('cube(1);', { runner: runnerReturning(ONE_TRIANGLE), maxTriangles: 0 })).rejects.toThrow(/triangle limit/);
  });

  it('enforces the wall-clock limit and aborts the worker signal', async () => {
    const seen: { signal: AbortSignal | null } = { signal: null };
    const runner: OpenScadRunner = (_job) => {
      seen.signal = _job.signal;
      return new Promise(() => {});
    };
    await expect(compileOpenScad('cube(100);', { runner, timeoutMs: 15 })).rejects.toThrow(/timed out after 15 ms/);
    expect(seen.signal).not.toBeNull();
    expect((seen.signal as AbortSignal | null)?.aborted).toBe(true);
  });

  it('forwards a caller abort signal', async () => {
    const controller = new AbortController();
    const runner: OpenScadRunner = () => new Promise(() => {});
    const pending = compileOpenScad('cube(100);', { runner, signal: controller.signal, timeoutMs: 1_000 });
    controller.abort(new Error('Stop requested'));
    await expect(pending).rejects.toThrow(/Stop requested/);
  });
});
