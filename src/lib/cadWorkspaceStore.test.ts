import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  CAD_JOB_CHANGE_EVENT,
  LATEST_CAD_JOB_STORAGE_KEY,
  clearLatestCadJob,
  downloadVerifiedArtifact,
  parseLatestCadJob,
  publishLatestCadJob,
  readLatestCadJob,
  readLatestSketchRaw,
  saveBlob,
  sha256BlobHex,
  subscribeLatestCadJob,
  type LatestCadJob,
} from './cadWorkspaceStore';

function installFakeBrowser() {
  const storage = new Map<string, string>();
  const target = new EventTarget();
  const fakeWindow = Object.assign(target, {
    localStorage: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => { storage.set(key, value); },
      removeItem: (key: string) => { storage.delete(key); },
    },
    setTimeout: (fn: () => void) => { fn(); return 0; },
  });
  vi.stubGlobal('window', fakeWindow);
  return { storage, fakeWindow };
}

const DESCRIPTOR = {
  manifest: 'manifest.json' as const,
  artifacts: [
    { name: 'geometry-qa.json', media_type: 'application/json', bytes: 12, sha256: 'a'.repeat(64) },
  ],
};

const JOB: LatestCadJob = {
  jobId: 'abcdef1234567890',
  descriptor: DESCRIPTOR,
  completedAt: 1_700_000_000_000,
  request: { template: 'wedge-2d' },
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('cad workspace store', () => {
  it('is SSR-safe when window is absent', () => {
    expect(readLatestCadJob()).toBeNull();
    expect(readLatestSketchRaw()).toBeNull();
    expect(publishLatestCadJob(JOB)).toBe(false);
    expect(() => clearLatestCadJob()).not.toThrow();
    expect(typeof subscribeLatestCadJob(() => {})).toBe('function');
    expect(() => saveBlob(new Blob(['x']), 'x.txt')).not.toThrow();
  });

  it('publishes, reads, subscribes and clears the latest job', () => {
    const { storage, fakeWindow } = installFakeBrowser();
    const events: string[] = [];
    fakeWindow.addEventListener(CAD_JOB_CHANGE_EVENT, () => events.push('changed'));
    const unsubscribe = subscribeLatestCadJob(() => events.push('subscribed'));

    expect(publishLatestCadJob(JOB)).toBe(true);
    expect(storage.get(LATEST_CAD_JOB_STORAGE_KEY)).toContain('abcdef1234567890');
    expect(readLatestCadJob()).toEqual(JOB);
    expect(events).toEqual(['changed', 'subscribed']);

    unsubscribe();
    clearLatestCadJob();
    expect(readLatestCadJob()).toBeNull();
    expect(events).toEqual(['changed', 'subscribed', 'changed']);
  });

  it('round-trips submitted part parameters in the latest job request', () => {
    const { storage } = installFakeBrowser();
    const withParameters: LatestCadJob = {
      ...JOB,
      request: {
        template: 'mounting-bracket-3d',
        parameters: {
          length_m: 0.12,
          width_m: 0.08,
          thickness_m: 0.006,
          hole_diameter_m: 0.008,
          hole_inset_m: 0.012,
          corner_radius_m: 0.004,
        },
      },
    };
    expect(publishLatestCadJob(withParameters)).toBe(true);
    expect(readLatestCadJob()).toEqual(withParameters);
    const stored = JSON.parse(storage.get(LATEST_CAD_JOB_STORAGE_KEY) ?? '{}') as {
      request?: { parameters?: { length_m?: number } };
    };
    expect(stored.request?.parameters?.length_m).toBe(0.12);
  });

  it('rejects malformed request parameters and still accepts older records', () => {
    expect(parseLatestCadJob(JOB)).toEqual(JOB);
    expect(parseLatestCadJob({
      ...JOB,
      request: { template: 'wedge-2d', parameters: { theta_deg: 11 } },
    })).toEqual({
      ...JOB,
      request: { template: 'wedge-2d', parameters: { theta_deg: 11 } },
    });
    expect(parseLatestCadJob({ ...JOB, request: { parameters: {} } }))
      .toEqual({ ...JOB, request: { parameters: {} } });
    const badParameters: unknown[] = [
      null,
      [],
      'theta_deg=11',
      { theta_deg: '11' },
      { theta_deg: Number.NaN },
      { theta_deg: Number.POSITIVE_INFINITY },
      { theta_deg: { value: 11 } },
      { Theta_deg: 11 },
      { '1theta': 11 },
      { theta_deg: 11, extra: null },
    ];
    for (const parameters of badParameters) {
      expect(parseLatestCadJob({
        ...JOB,
        request: { template: 'wedge-2d', parameters },
      })).toBeNull();
    }
    const tooMany: Record<string, number> = {};
    for (let index = 0; index < 17; index += 1) tooMany[`param_${index}`] = index;
    expect(parseLatestCadJob({ ...JOB, request: { template: 'wedge-2d', parameters: tooMany } })).toBeNull();
    expect(parseLatestCadJob({ ...JOB, request: { template: 'x'.repeat(129) } })).toBeNull();
  });

  it('ignores corrupt or invalid stored jobs', () => {
    const { storage } = installFakeBrowser();
    storage.set(LATEST_CAD_JOB_STORAGE_KEY, '{not json');
    expect(readLatestCadJob()).toBeNull();
    expect(parseLatestCadJob({ ...JOB, jobId: 'bad id' })).toBeNull();
    expect(parseLatestCadJob({ ...JOB, descriptor: { manifest: 'manifest.json', artifacts: [] } })).toBeNull();
    expect(parseLatestCadJob({ ...JOB, completedAt: -1 })).toBeNull();
    storage.set(LATEST_CAD_JOB_STORAGE_KEY, JSON.stringify({ ...JOB, jobId: 'bad' }));
    expect(readLatestCadJob()).toBeNull();
  });

  it('refuses to publish an invalid descriptor', () => {
    installFakeBrowser();
    expect(publishLatestCadJob({ ...JOB, descriptor: { manifest: 'manifest.json', artifacts: [] } })).toBe(false);
  });

  it('reads the latest sketch raw JSON only when available', () => {
    const { storage } = installFakeBrowser();
    expect(readLatestSketchRaw()).toBeNull();
    storage.set('aeroforge.cad.latestSketch.v1', '{"schema":"x"}');
    expect(readLatestSketchRaw()).toBe('{"schema":"x"}');
  });

  it('downloads an artifact and verifies its SHA-256', async () => {
    const bytes = new Blob(['{"passed":true}'], { type: 'application/json' });
    const hash = await sha256BlobHex(bytes);
    const fetchImpl = vi.fn(async () => ({
      ok: true,
      status: 200,
      blob: async () => bytes,
      text: async () => '',
    })) as unknown as typeof fetch;

    const result = await downloadVerifiedArtifact('abcdef1234567890', 'geometry-qa.json', hash, fetchImpl);
    expect(result.verified).toBe(true);
    expect(result.sha256).toBe(hash);
    expect(fetchImpl).toHaveBeenCalledWith('/v1/jobs/abcdef1234567890/artifacts/geometry-qa.json', { method: 'GET' });
  });

  it('forwards auth headers from the job service provider when supplied', async () => {
    const bytes = new Blob(['{"passed":true}'], { type: 'application/json' });
    const hash = await sha256BlobHex(bytes);
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return { ok: true, status: 200, blob: async () => bytes, text: async () => '' };
    }) as unknown as typeof fetch;
    const headersProvider = vi.fn(async () => ({
      Authorization: 'Bearer token.value',
      'X-Project-ID': '11111111-1111-4111-8111-111111111111',
    }));

    const result = await downloadVerifiedArtifact(
      'abcdef1234567890', 'geometry-qa.json', hash, fetchImpl, headersProvider,
    );
    expect(result.verified).toBe(true);
    expect(headersProvider).toHaveBeenCalledTimes(1);
    expect(calls[0].url).toBe('/v1/jobs/abcdef1234567890/artifacts/geometry-qa.json');
    expect(calls[0].init).toEqual({
      method: 'GET',
      headers: {
        Authorization: 'Bearer token.value',
        'X-Project-ID': '11111111-1111-4111-8111-111111111111',
      },
    });
  });

  it('rejects a hash mismatch and reports API failures', async () => {
    const bytes = new Blob(['original']);
    const wrong = 'b'.repeat(64);
    const okFetch = vi.fn(async () => ({ ok: true, status: 200, blob: async () => bytes, text: async () => '' })) as unknown as typeof fetch;
    await expect(downloadVerifiedArtifact('abcdef1234567890', 'part.stl', wrong, okFetch)).rejects.toThrow(/Hash mismatch/);

    const failFetch = vi.fn(async () => ({
      ok: false,
      status: 404,
      blob: async () => new Blob([]),
      text: async () => JSON.stringify({ error: { status: 'not_found', detail: 'artifact not available' } }),
    })) as unknown as typeof fetch;
    await expect(downloadVerifiedArtifact('abcdef1234567890', 'part.stl', wrong, failFetch))
      .rejects.toThrow(/404.*artifact not available/);
  });

  it('validates inputs before fetching', async () => {
    const fetchImpl = vi.fn() as unknown as typeof fetch;
    await expect(downloadVerifiedArtifact('bad id', 'part.stl', 'a'.repeat(64), fetchImpl)).rejects.toThrow(/Job id/);
    await expect(downloadVerifiedArtifact('abcdef1234567890', '../escape', 'a'.repeat(64), fetchImpl)).rejects.toThrow(/Artifact name/);
    await expect(downloadVerifiedArtifact('abcdef1234567890', 'part.stl', 'nope', fetchImpl)).rejects.toThrow(/SHA-256/);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});
