// Browser-local OpenSCAD WASM compile wrapper.
//
// The OpenSCAD runtime is vendored from CADAM (see
// public/vendor/cadam/ATTRIBUTION.md). It runs in a short-lived Web Worker so a
// slow or runaway model cannot block the UI; the caller enforces source, output,
// triangle, and wall-clock limits. The input is explicit user-editable SCAD
// source, never model-written code, and no network request leaves the origin.

import { meshBounds3, parseStl, type MeshBounds3, type Triangle3 } from './cadArtifacts';

export const OPEN_SCAD_SOURCE_LIMIT_BYTES = 128 * 1024;
export const OPEN_SCAD_OUTPUT_LIMIT_BYTES = 64 * 1024 * 1024;
export const OPEN_SCAD_TRIANGLE_LIMIT = 250_000;
export const OPEN_SCAD_TIMEOUT_MS = 30_000;

export interface OpenScadRunnerJob {
  readonly code: string;
  readonly wasmBaseUrl: string;
  readonly maxOutputBytes: number;
  readonly signal: AbortSignal;
}

export interface OpenScadRunnerResponse {
  readonly stl: Uint8Array;
  readonly stdout: readonly string[];
  readonly stderr: readonly string[];
}

export type OpenScadRunner = (job: OpenScadRunnerJob) => Promise<OpenScadRunnerResponse>;

export interface OpenScadCompileOptions {
  wasmBaseUrl?: string;
  timeoutMs?: number;
  maxSourceBytes?: number;
  maxOutputBytes?: number;
  maxTriangles?: number;
  signal?: AbortSignal;
  runner?: OpenScadRunner;
}

export interface OpenScadCompileResult {
  readonly stl: Uint8Array;
  readonly format: 'binary' | 'ascii';
  readonly triangles: readonly Triangle3[];
  readonly triangleCount: number;
  readonly bounds: MeshBounds3;
  readonly byteLength: number;
  readonly stdout: readonly string[];
  readonly stderr: readonly string[];
  readonly elapsedMs: number;
}

export interface OpenScadExample {
  readonly id: 'cube' | 'bracket' | 'flange';
  readonly label: string;
  readonly description: string;
  readonly source: string;
}

export const OPEN_SCAD_EXAMPLES: readonly OpenScadExample[] = [
  {
    id: 'cube',
    label: 'Block',
    description: '40 x 30 x 10 mm block',
    source: `// AeroForge example: 40 x 30 x 10 mm block
cube([40, 30, 10], center = false);
`,
  },
  {
    id: 'bracket',
    label: 'Bracket + hole',
    description: '60 x 32 x 8 mm bracket with a 10 mm hole',
    source: `// AeroForge example: 60 x 32 x 8 mm bracket with a 10 mm hole
difference() {
    cube([60, 32, 8], center = false);
    translate([30, 16, -1])
        cylinder(h = 10, d = 10, $fn = 64);
}
`,
  },
  {
    id: 'flange',
    label: 'Flange',
    description: '90 mm flange, 8 mm thick, 30 mm bore, 6 bolt holes',
    source: `// AeroForge example: 90 mm flange with a 30 mm bore and 6 x 8 mm bolt holes
$fn = 96;
difference() {
    cylinder(h = 8, d = 90);
    translate([0, 0, -1])
        cylinder(h = 10, d = 30);
    for (a = [0 : 60 : 359]) {
        rotate([0, 0, a])
            translate([34, 0, -1])
                cylinder(h = 10, d = 8, $fn = 32);
    }
}
`,
  },
];

// The worker is embedded as source text. It is loaded from a blob: URL (already
// allowed by worker-src) and dynamically imports the same-origin Emscripten
// module from the vendored path. A new worker is created per compile so a crash
// or abort cannot poison later runs.
const OPEN_SCAD_WORKER_SOURCE = `
self.onmessage = async (event) => {
  const { code, wasmBaseUrl, maxOutputBytes } = event.data;
  const stdout = [];
  const stderr = [];
  try {
    const runtime = await import(wasmBaseUrl + 'openscad.js');
    const factory = runtime.default;
    const instance = await factory({
      noInitialRun: true,
      print: (text) => stdout.push(String(text)),
      printErr: (text) => stderr.push(String(text)),
      locateFile: (path) => wasmBaseUrl + path,
    });
    instance.FS.writeFile('/input.scad', code);
    let exitCode = 0;
    try {
      exitCode = instance.callMain([
        '/input.scad',
        '-o',
        '/out.stl',
        '--export-format=binstl',
        '--backend=manifold',
        '--enable=lazy-union',
      ]);
    } catch (error) {
      throw new Error('OpenSCAD exited with an error: ' + (error instanceof Error ? error.message : String(error)));
    }
    if (exitCode !== 0) {
      const detail = [...stderr, ...stdout].join('\\n').trim();
      throw new Error(detail || 'OpenSCAD exited with status ' + String(exitCode));
    }
    const output = instance.FS.readFile('/out.stl', { encoding: 'binary' });
    const bytes = output instanceof Uint8Array ? output : new Uint8Array(output);
    if (bytes.byteLength === 0) throw new Error('OpenSCAD produced an empty STL file.');
    if (bytes.byteLength > maxOutputBytes) {
      throw new Error('OpenSCAD output is ' + String(bytes.byteLength) + ' bytes; the limit is ' + String(maxOutputBytes) + ' bytes.');
    }
    const copy = bytes.slice();
    self.postMessage({ ok: true, stl: copy.buffer, stdout, stderr }, [copy.buffer]);
  } catch (error) {
    self.postMessage({
      ok: false,
      error: error instanceof Error ? error.message : String(error),
      stdout,
      stderr,
    });
  }
};
`;

export function defaultOpenScadBaseUrl(): string {
  if (typeof window !== 'undefined' && window.location?.origin) {
    return new URL('/vendor/cadam/', window.location.origin).href;
  }
  return '/vendor/cadam/';
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function abortError(reason: unknown, fallback: string): Error {
  if (reason instanceof Error) return reason;
  if (typeof reason === 'string' && reason.trim()) return new Error(reason);
  return new Error(fallback);
}

export const runOpenScadInWorker: OpenScadRunner = (job) => {
  if (typeof Worker === 'undefined' || typeof Blob === 'undefined' || typeof URL === 'undefined') {
    return Promise.reject(new Error('This browser does not support the Web Worker API needed for local OpenSCAD compilation.'));
  }
  if (job.signal.aborted) {
    return Promise.reject(abortError(job.signal.reason, 'OpenSCAD compilation was cancelled.'));
  }

  return new Promise<OpenScadRunnerResponse>((resolve, reject) => {
    let worker: Worker;
    let blobUrl = '';
    let settled = false;
    const cleanup = () => {
      job.signal.removeEventListener('abort', onAbort);
      worker?.terminate();
      if (blobUrl) URL.revokeObjectURL(blobUrl);
    };
    const fail = (error: unknown) => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(error instanceof Error ? error : new Error(String(error)));
    };
    const onAbort = () => fail(abortError(job.signal.reason, 'OpenSCAD compilation was cancelled.'));

    try {
      const blob = new Blob([OPEN_SCAD_WORKER_SOURCE], { type: 'text/javascript' });
      blobUrl = URL.createObjectURL(blob);
      worker = new Worker(blobUrl, { type: 'module' });
    } catch (error) {
      fail(new Error(`Could not start the OpenSCAD worker: ${errorMessage(error)}`));
      return;
    }

    worker.onmessage = (event: MessageEvent) => {
      if (settled) return;
      const data = event.data as
        | { ok: true; stl: ArrayBuffer; stdout?: string[]; stderr?: string[] }
        | { ok: false; error?: string; stdout?: string[]; stderr?: string[] };
      const stdout = Array.isArray(data.stdout) ? data.stdout : [];
      const stderr = Array.isArray(data.stderr) ? data.stderr : [];
      if (data.ok) {
        if (!(data.stl instanceof ArrayBuffer)) {
          fail(new Error('OpenSCAD worker returned no STL bytes.'));
          return;
        }
        settled = true;
        cleanup();
        resolve({ stl: new Uint8Array(data.stl), stdout, stderr });
        return;
      }
      const detail = [...stderr, ...stdout].filter(Boolean).join('\n').trim();
      fail(new Error(detail || data.error || 'OpenSCAD compilation failed.'));
    };
    worker.onerror = (event: ErrorEvent) => {
      fail(new Error(event.message || 'OpenSCAD worker failed to load.'));
    };
    worker.onmessageerror = () => {
      fail(new Error('OpenSCAD worker returned a message that could not be read.'));
    };
    job.signal.addEventListener('abort', onAbort, { once: true });
    worker.postMessage({ code: job.code, wasmBaseUrl: job.wasmBaseUrl, maxOutputBytes: job.maxOutputBytes });
  });
};

export async function compileOpenScad(
  source: string,
  options: OpenScadCompileOptions = {},
): Promise<OpenScadCompileResult> {
  if (typeof source !== 'string') throw new Error('OpenSCAD source must be text.');
  if (!source.trim()) throw new Error('Enter OpenSCAD source before compiling.');
  const sourceBytes = new TextEncoder().encode(source).byteLength;
  const maxSourceBytes = options.maxSourceBytes ?? OPEN_SCAD_SOURCE_LIMIT_BYTES;
  if (sourceBytes > maxSourceBytes) {
    throw new Error(`OpenSCAD source is ${sourceBytes} bytes; the limit is ${maxSourceBytes} bytes.`);
  }

  const maxOutputBytes = options.maxOutputBytes ?? OPEN_SCAD_OUTPUT_LIMIT_BYTES;
  const maxTriangles = options.maxTriangles ?? OPEN_SCAD_TRIANGLE_LIMIT;
  const timeoutMs = options.timeoutMs ?? OPEN_SCAD_TIMEOUT_MS;
  if (!(timeoutMs > 0) || !Number.isFinite(timeoutMs)) throw new Error('OpenSCAD timeout must be a positive number.');
  if (!(maxOutputBytes > 0) || !Number.isFinite(maxOutputBytes)) throw new Error('OpenSCAD output limit must be a positive number.');
  if (!(maxTriangles > 0) || !Number.isFinite(maxTriangles)) throw new Error('OpenSCAD triangle limit must be a positive number.');

  const runner = options.runner ?? runOpenScadInWorker;
  const wasmBaseUrl = options.wasmBaseUrl ?? defaultOpenScadBaseUrl();
  const controller = new AbortController();
  let timedOut = false;
  let rejectAbort: (error: Error) => void = () => {};
  const abortPromise = new Promise<never>((_, reject) => {
    rejectAbort = reject;
  });
  const abort = (error: Error) => {
    if (controller.signal.aborted) return;
    controller.abort(error);
    rejectAbort(error);
  };
  const onExternalAbort = () => abort(abortError(options.signal?.reason, 'OpenSCAD compilation was cancelled.'));
  if (options.signal) {
    if (options.signal.aborted) onExternalAbort();
    else options.signal.addEventListener('abort', onExternalAbort, { once: true });
  }
  const timer = setTimeout(() => {
    timedOut = true;
    abort(new Error(`OpenSCAD compilation timed out after ${timeoutMs} ms.`));
  }, timeoutMs);

  const started = Date.now();
  try {
    const response = await Promise.race([
      runner({ code: source, wasmBaseUrl, maxOutputBytes, signal: controller.signal }),
      abortPromise,
    ]);
    if (timedOut) throw new Error(`OpenSCAD compilation timed out after ${timeoutMs} ms.`);
    if (controller.signal.aborted) throw abortError(controller.signal.reason, 'OpenSCAD compilation was cancelled.');

    if (!(response.stl instanceof Uint8Array)) {
      throw new Error('OpenSCAD runner returned no STL bytes.');
    }
    const stl = response.stl;
    if (stl.byteLength === 0) throw new Error('OpenSCAD produced an empty STL file.');
    if (stl.byteLength > maxOutputBytes) {
      throw new Error(`OpenSCAD output is ${stl.byteLength} bytes; the limit is ${maxOutputBytes} bytes.`);
    }

    let parsed: ReturnType<typeof parseStl>;
    try {
      parsed = parseStl(stl);
    } catch (error) {
      throw new Error(`OpenSCAD output is not a valid STL: ${errorMessage(error)}`);
    }
    if (parsed.triangles.length === 0) throw new Error('OpenSCAD produced an STL with no triangles.');
    if (parsed.triangles.length > maxTriangles) {
      throw new Error(`OpenSCAD produced ${parsed.triangles.length} triangles; the limit is ${maxTriangles}.`);
    }
    const bounds = meshBounds3(parsed.triangles);
    if (!bounds) throw new Error('OpenSCAD output has no finite bounds.');
    for (const value of [...bounds.min, ...bounds.max, ...bounds.size]) {
      if (!Number.isFinite(value)) throw new Error('OpenSCAD output has non-finite coordinates.');
    }

    return {
      stl: stl.slice(),
      format: parsed.format,
      triangles: parsed.triangles,
      triangleCount: parsed.triangles.length,
      bounds,
      byteLength: stl.byteLength,
      stdout: response.stdout ?? [],
      stderr: response.stderr ?? [],
      elapsedMs: Math.max(0, Date.now() - started),
    };
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener('abort', onExternalAbort);
    if (!controller.signal.aborted) controller.abort(new Error('OpenSCAD compile finished.'));
  }
}
