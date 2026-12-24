import { afterEach, describe, expect, it, vi } from 'vitest';
import { JOB_AUTH_HEADER, PROJECT_SCOPE_HEADER } from './jobContract';
import {
  createJobServiceTransport,
  initializeJobService,
  jobServiceAuthHeaders,
  resolveJobService,
} from './jobService';

const projectId = '11111111-1111-4111-8111-111111111111';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('job service wiring', () => {
  it('uses the local dev proxy in the demo build without a host adapter', async () => {
    vi.stubGlobal('window', {});
    const resolution = resolveJobService(false);
    expect(resolution.mode).toBe('local-proxy');
    await expect(jobServiceAuthHeaders(resolution)).resolves.toEqual({});
  });

  it('initializes without fetching or storage in the demo build', async () => {
    vi.stubGlobal('window', {});
    const fetchStub = vi.fn(async () => {
      throw new Error('demo mode must not fetch job service config');
    });
    vi.stubGlobal('fetch', fetchStub);
    await initializeJobService({ production: false });
    expect(fetchStub).not.toHaveBeenCalled();
    expect(resolveJobService(false).mode).toBe('local-proxy');
  });

  it('lets a host adapter take precedence over built-in runtime config startup', async () => {
    const getAccessToken = vi.fn(async () => 'host.token');
    vi.stubGlobal('window', { aeroforgeJobService: { projectId, getAccessToken } });
    const fetchStub = vi.fn(async () => {
      throw new Error('host adapter must prevent runtime config fetch');
    });
    vi.stubGlobal('fetch', fetchStub);
    await initializeJobService({ production: true });
    expect(fetchStub).not.toHaveBeenCalled();
    await expect(jobServiceAuthHeaders(resolveJobService(true))).resolves.toEqual({
      [JOB_AUTH_HEADER]: 'Bearer host.token',
      [PROJECT_SCOPE_HEADER]: projectId,
    });
  });

  it('fails closed in production when the host adapter is missing', async () => {
    vi.stubGlobal('window', {});
    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('unavailable');
    expect(resolution.reason).toMatch(/not configured/i);
    await expect(jobServiceAuthHeaders(resolution)).rejects.toThrow(/not configured/i);

    const transport = createJobServiceTransport(resolution);
    await expect(transport.status('job1234567890')).rejects.toThrow(/not configured/i);
    await expect(transport.cancel('job1234567890')).rejects.toThrow(/not configured/i);
    await expect(transport.result('job1234567890')).rejects.toThrow(/not configured/i);
    await expect(transport.artifact('job1234567890', 'part.stl')).rejects.toThrow(/not configured/i);
    expect(typeof transport.subscribe('job1234567890', 0, () => {})).toBe('function');
  });

  it('reads the project scope and token fresh for each request', async () => {
    const getAccessToken = vi.fn()
      .mockResolvedValueOnce('token.one')
      .mockResolvedValueOnce('token.two');
    vi.stubGlobal('window', { aeroforgeJobService: { projectId, getAccessToken } });

    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('oidc-host');
    expect(resolution.configured).toBe(true);
    await expect(jobServiceAuthHeaders(resolution)).resolves.toEqual({
      [JOB_AUTH_HEADER]: 'Bearer token.one',
      [PROJECT_SCOPE_HEADER]: projectId,
    });
    await expect(jobServiceAuthHeaders(resolution)).resolves.toEqual({
      [JOB_AUTH_HEADER]: 'Bearer token.two',
      [PROJECT_SCOPE_HEADER]: projectId,
    });
    expect(getAccessToken).toHaveBeenCalledTimes(2);
  });

  it('rejects malformed host adapters', () => {
    const malformed = [
      'not-an-object',
      42,
      [],
      {},
      { projectId: 'not-a-uuid', getAccessToken: () => 'token' },
      { projectId, getAccessToken: 'not-a-function' },
    ];
    for (const value of malformed) {
      vi.stubGlobal('window', { aeroforgeJobService: value });
      expect(resolveJobService(true).mode).toBe('unavailable');
      expect(resolveJobService(false).mode).toBe('unavailable');
    }
  });

  it('rejects empty, malformed, or failed token providers before sending requests', async () => {
    for (const getAccessToken of [() => '', () => 'bad token', () => undefined as unknown as string]) {
      vi.stubGlobal('window', { aeroforgeJobService: { projectId, getAccessToken } });
      await expect(jobServiceAuthHeaders(resolveJobService(true)))
        .rejects.toThrow(/bearer token is empty or malformed/i);
    }
    vi.stubGlobal('window', {
      aeroforgeJobService: {
        projectId,
        getAccessToken: async () => { throw new Error('sign-in expired'); },
      },
    });
    await expect(jobServiceAuthHeaders(resolveJobService(true)))
      .rejects.toThrow(/sign-in failed: sign-in expired/i);
  });

  it('wires the production transport to same-origin /v1 with OIDC headers', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchStub = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return {
        ok: false,
        status: 401,
        text: async () => JSON.stringify({
          error: { status: 'unauthorized', detail: 'missing bearer token' },
        }),
      };
    });
    vi.stubGlobal('fetch', fetchStub);
    vi.stubGlobal('window', {
      aeroforgeJobService: { projectId, getAccessToken: async () => 'header.payload.signature' },
    });

    const transport = createJobServiceTransport(resolveJobService(true));
    await expect(transport.status('job1234567890')).rejects.toThrow(/unauthorized/);
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe('/v1/jobs/job1234567890');
    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers[JOB_AUTH_HEADER]).toBe('Bearer header.payload.signature');
    expect(headers[PROJECT_SCOPE_HEADER]).toBe(projectId);
  });
});
