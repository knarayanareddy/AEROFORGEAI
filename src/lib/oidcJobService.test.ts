import { afterEach, describe, expect, it, vi } from 'vitest';
import { JOB_AUTH_HEADER, PROJECT_SCOPE_HEADER } from './jobContract';
import {
  buildAuthorizationUrl,
  generatePkceVerifier,
  initializeBuiltInOidcJobService,
  JobServiceConfigError,
  OIDC_JOB_SERVICE_CONFIG_SCHEMA,
  OIDC_JOB_SERVICE_STORAGE_KEY,
  parseRuntimeJobServiceConfig,
  pkceS256Challenge,
} from './oidcJobService';
import { initializeJobService, jobServiceAuthHeaders, resolveJobService } from './jobService';

const origin = 'https://app.example.com';
const projectId = '11111111-1111-4111-8111-111111111111';
const verifier = 'a'.repeat(43);
const pendingState = 'state-abcdefghijklmnopqrstuvwxyz';

const validConfig = {
  schemaVersion: OIDC_JOB_SERVICE_CONFIG_SCHEMA,
  projectId,
  issuer: 'https://id.example.com/realms/aeroforge',
  clientId: 'aeroforge-web',
  audience: 'aeroforge-api',
  scopes: ['openid', 'profile', 'email'],
  authorizationEndpoint: '/oidc/auth',
  tokenEndpoint: '/oidc/token',
  redirectUri: `${origin}/`,
};

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

interface TestWindow {
  win: Window;
  storage: Map<string, string>;
  assign: ReturnType<typeof vi.fn>;
  replaceState: ReturnType<typeof vi.fn>;
  sessionStorage: {
    getItem: ReturnType<typeof vi.fn>;
    setItem: ReturnType<typeof vi.fn>;
    removeItem: ReturnType<typeof vi.fn>;
  };
  localStorageSet: ReturnType<typeof vi.fn>;
}

function installWindow(options: {
  readonly search?: string;
  readonly pathname?: string;
  readonly hash?: string;
  readonly pending?: { verifier: string; state: string; redirectUri: string };
} = {}): TestWindow {
  const storage = new Map<string, string>();
  if (options.pending) {
    storage.set(OIDC_JOB_SERVICE_STORAGE_KEY, JSON.stringify(options.pending));
  }
  const sessionStorage = {
    getItem: vi.fn((key: string) => storage.get(key) ?? null),
    setItem: vi.fn((key: string, value: string) => {
      storage.set(key, value);
    }),
    removeItem: vi.fn((key: string) => {
      storage.delete(key);
    }),
  };
  const assign = vi.fn();
  const replaceState = vi.fn();
  const localStorageSet = vi.fn();
  const win = {
    location: {
      origin,
      pathname: options.pathname ?? '/',
      search: options.search ?? '',
      hash: options.hash ?? '',
      assign,
    },
    history: { state: null, replaceState },
    sessionStorage,
    localStorage: { setItem: localStorageSet, getItem: vi.fn() },
  } as unknown as Window;
  vi.stubGlobal('window', win);
  return { win, storage, assign, replaceState, sessionStorage, localStorageSet };
}

type FetchCall = { readonly input: RequestInfo | URL; readonly init?: RequestInit };

function makeFetch(handlers: {
  readonly config?: () => Response | Promise<Response>;
  readonly token?: () => Response | Promise<Response>;
}): { fetchImpl: typeof fetch; calls: FetchCall[] } {
  const calls: FetchCall[] = [];
  const spy = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ input, init });
    if (String(input) === '/job-service-config.json') {
      if (handlers.config) return handlers.config();
      return jsonResponse(validConfig);
    }
    if (String(input) === '/oidc/token') {
      if (handlers.token) return handlers.token();
      return jsonResponse({ access_token: 'header.payload.signature', token_type: 'Bearer', expires_in: 300 });
    }
    return new Response('not found', { status: 404 });
  });
  return { fetchImpl: spy as unknown as typeof fetch, calls };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('built-in OIDC job service config and PKCE primitives', () => {
  it('computes the RFC 7636 S256 PKCE challenge for the known test vector', async () => {
    const knownVerifier = 'dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk';
    await expect(pkceS256Challenge(knownVerifier)).resolves.toBe('E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM');
    const generated = generatePkceVerifier();
    expect(generated).toMatch(/^[A-Za-z0-9\-._~]{43,128}$/);
    await expect(pkceS256Challenge(generated)).resolves.toMatch(/^[A-Za-z0-9_-]{43}$/);
  });

  it('parses a valid runtime config with normalized redirect URI', () => {
    const parsed = parseRuntimeJobServiceConfig(validConfig, origin);
    expect(parsed).toMatchObject({
      projectId,
      clientId: 'aeroforge-web',
      audience: 'aeroforge-api',
      scopes: ['openid', 'profile', 'email'],
      authorizationEndpoint: '/oidc/auth',
      tokenEndpoint: '/oidc/token',
      redirectUri: `${origin}/`,
    });
  });

  it('rejects invalid, cross-origin, or unsafe runtime configs', () => {
    const invalidConfigs: unknown[] = [
      null,
      [],
      { ...validConfig, schemaVersion: 'aeroforge.job-service.v0' },
      { ...validConfig, projectId: 'not-a-uuid' },
      { ...validConfig, issuer: 'http://id.example.com/realms/aeroforge' },
      { ...validConfig, clientId: '' },
      { ...validConfig, audience: '' },
      { ...validConfig, scopes: ['profile', 'email'] },
      { ...validConfig, scopes: ['openid', 'bad scope'] },
      { ...validConfig, authorizationEndpoint: 'https://evil.example/auth' },
      { ...validConfig, authorizationEndpoint: '//evil.example/auth' },
      { ...validConfig, authorizationEndpoint: '/oidc\\auth' },
      { ...validConfig, tokenEndpoint: 'https://evil.example/token' },
      { ...validConfig, tokenEndpoint: '/oidc/token#fragment' },
      { ...validConfig, redirectUri: 'https://evil.example/' },
      { ...validConfig, redirectUri: `${origin}/?x=1` },
      { ...validConfig, redirectUri: `${origin}/#fragment` },
      { ...validConfig, redirectUri: '' },
    ];
    for (const candidate of invalidConfigs) {
      expect(() => parseRuntimeJobServiceConfig(candidate, origin)).toThrow(JobServiceConfigError);
    }
  });

  it('rejects a plaintext HTTP redirect URI even on an HTTP origin', () => {
    const httpOrigin = 'http://app.example.com';
    expect(() => parseRuntimeJobServiceConfig(
      { ...validConfig, redirectUri: `${httpOrigin}/` },
      httpOrigin,
    )).toThrow(JobServiceConfigError);
  });

  it('builds a same-origin authorization URL with PKCE S256 parameters', async () => {
    const config = parseRuntimeJobServiceConfig(validConfig, origin);
    const challenge = await pkceS256Challenge('b'.repeat(43));
    const url = new URL(buildAuthorizationUrl(config, {
      state: pendingState,
      nonce: 'nonce-value-1234567890',
      codeChallenge: challenge,
    }, origin));
    expect(url.origin).toBe(origin);
    expect(url.pathname).toBe('/oidc/auth');
    expect(url.searchParams.get('response_type')).toBe('code');
    expect(url.searchParams.get('client_id')).toBe('aeroforge-web');
    expect(url.searchParams.get('redirect_uri')).toBe(`${origin}/`);
    expect(url.searchParams.get('scope')).toBe('openid profile email');
    expect(url.searchParams.get('state')).toBe(pendingState);
    expect(url.searchParams.get('nonce')).toBe('nonce-value-1234567890');
    expect(url.searchParams.get('code_challenge')).toBe(challenge);
    expect(url.searchParams.get('code_challenge_method')).toBe('S256');
  });

  it('redirects to sign-in and stores only verifier, state, and redirect URI', async () => {
    const env = installWindow();
    const { fetchImpl, calls } = makeFetch({});
    await initializeBuiltInOidcJobService({ fetchImpl });

    expect(calls).toHaveLength(1);
    expect(String(calls[0].input)).toBe('/job-service-config.json');
    expect(calls[0].init).toMatchObject({
      cache: 'no-store',
      credentials: 'same-origin',
      redirect: 'error',
    });
    expect(env.assign).toHaveBeenCalledTimes(1);
    const assigned = new URL(String(env.assign.mock.calls[0][0]));
    expect(assigned.origin).toBe(origin);
    expect(assigned.pathname).toBe('/oidc/auth');
    expect(assigned.searchParams.get('response_type')).toBe('code');
    expect(assigned.searchParams.get('code_challenge_method')).toBe('S256');

    expect([...env.storage.keys()]).toEqual([OIDC_JOB_SERVICE_STORAGE_KEY]);
    const stored = JSON.parse(env.storage.get(OIDC_JOB_SERVICE_STORAGE_KEY) ?? '{}') as Record<string, unknown>;
    expect(Object.keys(stored).sort()).toEqual(['redirectUri', 'state', 'verifier']);
    expect(stored.redirectUri).toBe(`${origin}/`);
    expect(stored.state).toBe(assigned.searchParams.get('state'));
    expect(stored.verifier).toMatch(/^[A-Za-z0-9\-._~]{43,128}$/);
    expect(assigned.searchParams.get('code_challenge')).toBe(await pkceS256Challenge(String(stored.verifier)));
    expect(assigned.searchParams.get('nonce')).toBeTruthy();
    expect(env.localStorageSet).not.toHaveBeenCalled();
  });

  it('remains unavailable and does not redirect when the config is missing or fails to load', async () => {
    const missing = installWindow();
    const missingFetch = makeFetch({ config: () => new Response('not found', { status: 404 }) });
    // initializeJobService uses global fetch; exercise the startup path with a stub.
    vi.stubGlobal('fetch', missingFetch.fetchImpl);
    await initializeJobService({ production: true });
    expect(missingFetch.calls).toHaveLength(1);
    expect(missing.assign).not.toHaveBeenCalled();
    expect((missing.win as unknown as { aeroforgeJobService?: unknown }).aeroforgeJobService).toBeUndefined();
    const missingResolution = resolveJobService(true);
    expect(missingResolution.mode).toBe('unavailable');
    expect(missingResolution.reason).toMatch(/not configured/i);

    const failing = installWindow();
    const failingFetch = makeFetch({ config: () => new Response('oops', { status: 503 }) });
    await initializeBuiltInOidcJobService({ fetchImpl: failingFetch.fetchImpl });
    expect(failing.assign).not.toHaveBeenCalled();
    const failedResolution = resolveJobService(true);
    expect(failedResolution.mode).toBe('unavailable');
    expect(failedResolution.reason).toMatch(/HTTP 503/i);
  });

  it('reports an invalid runtime config clearly without redirecting', async () => {
    const env = installWindow();
    const { fetchImpl } = makeFetch({
      config: () => jsonResponse({ ...validConfig, tokenEndpoint: 'https://evil.example/token' }),
    });
    await initializeBuiltInOidcJobService({ fetchImpl });
    expect(env.assign).not.toHaveBeenCalled();
    expect(env.localStorageSet).not.toHaveBeenCalled();
    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('unavailable');
    expect(resolution.reason).toMatch(/config is invalid/i);
  });

  it('keeps a valid host adapter as the first priority and never fetches runtime config', async () => {
    const getAccessToken = vi.fn(async () => 'host.token');
    vi.stubGlobal('window', {
      aeroforgeJobService: { projectId, getAccessToken },
    });
    const fetchStub = vi.fn(async () => {
      throw new Error('fetch must not be called when a host adapter exists');
    });
    vi.stubGlobal('fetch', fetchStub);
    await initializeJobService({ production: true });
    expect(fetchStub).not.toHaveBeenCalled();
    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('oidc-host');
    await expect(jobServiceAuthHeaders(resolution)).resolves.toEqual({
      [JOB_AUTH_HEADER]: 'Bearer host.token',
      [PROJECT_SCOPE_HEADER]: projectId,
    });
  });

  it('keeps a malformed host adapter fail-closed and does not replace it with runtime config', async () => {
    vi.stubGlobal('window', { aeroforgeJobService: { projectId: 'not-a-uuid' } });
    const fetchStub = vi.fn(async () => {
      throw new Error('fetch must not be called');
    });
    vi.stubGlobal('fetch', fetchStub);
    await initializeJobService({ production: true });
    expect(fetchStub).not.toHaveBeenCalled();
    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('unavailable');
    expect(resolution.reason).toMatch(/valid project UUID/i);
  });

  it('does not touch config or storage in demo mode', async () => {
    vi.stubGlobal('window', {});
    const fetchStub = vi.fn(async () => {
      throw new Error('fetch must not be called in demo mode');
    });
    vi.stubGlobal('fetch', fetchStub);
    await initializeJobService({ production: false });
    expect(fetchStub).not.toHaveBeenCalled();
    expect(resolveJobService(false).mode).toBe('local-proxy');
  });
});

describe('built-in OIDC callback handling', () => {
  it('exchanges the code with PKCE, sets the adapter, keeps the token in memory, and cleans the URL', async () => {
    let clock = 1_000;
    const env = installWindow({
      search: `?keep=yes&code=auth-code-123&state=${pendingState}`,
      pending: { verifier, state: pendingState, redirectUri: `${origin}/` },
    });
    const { fetchImpl, calls } = makeFetch({});
    await initializeBuiltInOidcJobService({ fetchImpl, now: () => clock });

    expect(calls).toHaveLength(2);
    expect(String(calls[1].input)).toBe('/oidc/token');
    expect(calls[1].init?.method).toBe('POST');
    expect(calls[1].init?.headers).toMatchObject({
      Accept: 'application/json',
      'Content-Type': 'application/x-www-form-urlencoded',
    });
    const body = new URLSearchParams(String(calls[1].init?.body));
    expect(body.get('grant_type')).toBe('authorization_code');
    expect(body.get('code')).toBe('auth-code-123');
    expect(body.get('redirect_uri')).toBe(`${origin}/`);
    expect(body.get('client_id')).toBe('aeroforge-web');
    expect(body.get('code_verifier')).toBe(verifier);
    expect(body.has('client_secret')).toBe(false);

    expect(env.assign).not.toHaveBeenCalled();
    expect(env.replaceState).toHaveBeenCalledWith(null, '', '/?keep=yes');
    expect(env.storage.has(OIDC_JOB_SERVICE_STORAGE_KEY)).toBe(false);
    expect(env.localStorageSet).not.toHaveBeenCalled();

    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('oidc-host');
    expect(resolution.projectId).toBe(projectId);
    await expect(jobServiceAuthHeaders(resolution)).resolves.toEqual({
      [JOB_AUTH_HEADER]: 'Bearer header.payload.signature',
      [PROJECT_SCOPE_HEADER]: projectId,
    });

    // No storage entry contains the access token.
    for (const value of env.storage.values()) {
      expect(value).not.toContain('header.payload.signature');
    }
    for (const call of env.sessionStorage.setItem.mock.calls) {
      expect(String(call[1])).not.toContain('header.payload.signature');
    }

    clock = 302_000;
    await expect(jobServiceAuthHeaders(resolveJobService(true))).rejects.toThrow(/expired/i);
  });

  it('rejects a state mismatch without exchanging the code and cleans the callback query', async () => {
    const env = installWindow({
      search: `?code=auth-code-123&state=wrong-state-1234567890`,
      pending: { verifier, state: pendingState, redirectUri: `${origin}/` },
    });
    const tokenSpy = vi.fn(() => jsonResponse({ access_token: 'should.not.exist', expires_in: 300 }));
    const { fetchImpl, calls } = makeFetch({ token: tokenSpy });
    await initializeBuiltInOidcJobService({ fetchImpl });

    expect(calls).toHaveLength(1);
    expect(tokenSpy).not.toHaveBeenCalled();
    expect(env.assign).not.toHaveBeenCalled();
    expect(env.replaceState).toHaveBeenCalledWith(null, '', '/');
    expect(env.storage.has(OIDC_JOB_SERVICE_STORAGE_KEY)).toBe(false);
    expect((env.win as unknown as { aeroforgeJobService?: unknown }).aeroforgeJobService).toBeUndefined();
    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('unavailable');
    expect(resolution.reason).toMatch(/state did not match/i);
  });

  it('rejects a callback on a path other than the configured redirect URI', async () => {
    const env = installWindow({
      pathname: '/wrong-path',
      search: `?code=auth-code-123&state=${pendingState}`,
      pending: { verifier, state: pendingState, redirectUri: `${origin}/` },
    });
    const tokenSpy = vi.fn(() => jsonResponse({ access_token: 'should.not.exist', expires_in: 300 }));
    const { fetchImpl, calls } = makeFetch({ token: tokenSpy });
    await initializeBuiltInOidcJobService({ fetchImpl });

    expect(calls).toHaveLength(1);
    expect(tokenSpy).not.toHaveBeenCalled();
    expect(env.assign).not.toHaveBeenCalled();
    expect(env.replaceState).toHaveBeenCalledWith(null, '', '/wrong-path');
    expect(env.storage.has(OIDC_JOB_SERVICE_STORAGE_KEY)).toBe(false);
    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('unavailable');
    expect(resolution.reason).toMatch(/callback path does not match/i);
  });

  it('stays fail-closed without redirecting again when the token exchange fails', async () => {
    const env = installWindow({
      search: `?code=auth-code-123&state=${pendingState}`,
      pending: { verifier, state: pendingState, redirectUri: `${origin}/` },
    });
    const { fetchImpl } = makeFetch({
      token: () => jsonResponse({ error: 'invalid_grant' }, 400),
    });
    await initializeBuiltInOidcJobService({ fetchImpl });

    expect(env.assign).not.toHaveBeenCalled();
    expect(env.replaceState).toHaveBeenCalledWith(null, '', '/');
    expect(env.storage.has(OIDC_JOB_SERVICE_STORAGE_KEY)).toBe(false);
    expect(env.localStorageSet).not.toHaveBeenCalled();
    expect((env.win as unknown as { aeroforgeJobService?: unknown }).aeroforgeJobService).toBeUndefined();
    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('unavailable');
    expect(resolution.reason).toMatch(/sign-in failed/i);
    expect(resolution.reason).toMatch(/invalid_grant/i);
  });

  it('handles an identity-provider error callback without exchanging a code', async () => {
    const env = installWindow({
      search: `?error=access_denied&state=${pendingState}`,
      pending: { verifier, state: pendingState, redirectUri: `${origin}/` },
    });
    const tokenSpy = vi.fn(() => jsonResponse({ access_token: 'x', expires_in: 300 }));
    const { fetchImpl, calls } = makeFetch({ token: tokenSpy });
    await initializeBuiltInOidcJobService({ fetchImpl });
    expect(calls).toHaveLength(1);
    expect(tokenSpy).not.toHaveBeenCalled();
    expect(env.assign).not.toHaveBeenCalled();
    expect(env.replaceState).toHaveBeenCalledWith(null, '', '/');
    expect(env.storage.has(OIDC_JOB_SERVICE_STORAGE_KEY)).toBe(false);
    const resolution = resolveJobService(true);
    expect(resolution.mode).toBe('unavailable');
    expect(resolution.reason).toMatch(/access_denied/i);
  });
});
