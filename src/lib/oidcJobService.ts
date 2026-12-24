// Built-in same-origin OIDC Authorization Code + PKCE public-client adapter.
//
// The production release can read `/job-service-config.json` at startup and
// complete sign-in without a host-written bootstrap script. The flow stays on
// the reviewed HTTPS origin: the authorization and token endpoints in the
// runtime config are same-origin paths (reverse-proxied to the identity
// provider), so the production CSP keeps `connect-src 'self'`.
//
// The access token lives only in a closure in memory. Session storage holds
// only the one-time PKCE verifier, state, and redirect URI needed to finish the
// redirect. The token is never written to localStorage or sessionStorage.

export const OIDC_JOB_SERVICE_CONFIG_PATH = '/job-service-config.json';
export const OIDC_JOB_SERVICE_CONFIG_SCHEMA = 'aeroforge.job-service.v1';
export const OIDC_JOB_SERVICE_STORAGE_KEY = 'aeroforge.job-service.oidc.v1';

const OIDC_FAILURE_STATUS_KEY = '__aeroforgeOidcJobServiceFailure';
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const SCOPE_TOKEN_PATTERN = /^[A-Za-z0-9._~:/-]+$/;
const PKCE_VERIFIER_PATTERN = /^[A-Za-z0-9\-._~]{43,128}$/;
const CALLBACK_PARAMS = [
  'code',
  'state',
  'error',
  'error_description',
  'error_uri',
  'iss',
  'session_state',
] as const;

export interface RuntimeJobServiceConfig {
  readonly schemaVersion: typeof OIDC_JOB_SERVICE_CONFIG_SCHEMA;
  readonly projectId: string;
  readonly issuer: string;
  readonly clientId: string;
  readonly audience: string;
  readonly scopes: readonly string[];
  readonly authorizationEndpoint: string;
  readonly tokenEndpoint: string;
  readonly redirectUri: string;
}

interface PendingSignIn {
  readonly verifier: string;
  readonly state: string;
  readonly redirectUri: string;
}

export interface InitializeOidcOptions {
  readonly fetchImpl?: typeof fetch;
  readonly cryptoImpl?: Crypto;
  readonly now?: () => number;
}

export class JobServiceConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'JobServiceConfigError';
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function configError(detail: string): never {
  throw new JobServiceConfigError(`Job service config is invalid: ${detail}.`);
}

function validateSameOriginEndpoint(value: unknown, label: string, origin: string): string {
  if (
    typeof value !== 'string'
    || !value.startsWith('/')
    || value.startsWith('//')
    || value.includes('\\')
    || value.includes('#')
    || [...value].some((char) => {
      const code = char.charCodeAt(0);
      return code < 0x20 || code === 0x7f;
    })
  ) {
    configError(`${label} must be a same-origin absolute path`);
  }
  let parsed: URL;
  try {
    parsed = new URL(value, origin);
  } catch {
    configError(`${label} is not a valid path`);
  }
  if (parsed.origin !== origin) {
    configError(`${label} must stay on the app origin`);
  }
  return value;
}

function validateRedirectUri(value: unknown, origin: string): string {
  if (typeof value !== 'string' || value.length === 0) {
    configError('redirectUri is required');
  }
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    configError('redirectUri is not a valid URL');
  }
  if (parsed.origin !== origin) {
    configError('redirectUri must use the app origin');
  }
  if (parsed.protocol !== 'https:') {
    configError('redirectUri must use HTTPS');
  }
  if (parsed.username || parsed.password || parsed.hash || parsed.search) {
    configError('redirectUri must not contain credentials, a query, or a hash');
  }
  if (!parsed.pathname.startsWith('/')) {
    configError('redirectUri path must start with /');
  }
  return parsed.href;
}

export function parseRuntimeJobServiceConfig(
  raw: unknown,
  origin: string,
): RuntimeJobServiceConfig {
  if (!isRecord(raw)) configError('expected a JSON object');
  if (raw.schemaVersion !== OIDC_JOB_SERVICE_CONFIG_SCHEMA) {
    configError(`schemaVersion must be ${OIDC_JOB_SERVICE_CONFIG_SCHEMA}`);
  }
  if (typeof raw.projectId !== 'string' || !UUID_PATTERN.test(raw.projectId)) {
    configError('projectId must be a UUID');
  }
  if (typeof raw.issuer !== 'string') configError('issuer is required');
  let issuer: URL;
  try {
    issuer = new URL(raw.issuer);
  } catch {
    configError('issuer is not a valid URL');
  }
  if (issuer.protocol !== 'https:' || issuer.username || issuer.password) {
    configError('issuer must be an HTTPS URL without credentials');
  }
  if (typeof raw.clientId !== 'string' || !raw.clientId.trim() || /\s/.test(raw.clientId)) {
    configError('clientId is required and must not contain whitespace');
  }
  if (typeof raw.audience !== 'string' || !raw.audience.trim() || /\s/.test(raw.audience)) {
    configError('audience is required and must not contain whitespace');
  }
  if (!Array.isArray(raw.scopes) || raw.scopes.length === 0) {
    configError('scopes must be a non-empty array');
  }
  const scopes: string[] = [];
  for (const scope of raw.scopes) {
    if (typeof scope !== 'string' || !SCOPE_TOKEN_PATTERN.test(scope)) {
      configError('scopes must contain valid scope tokens');
    }
    if (!scopes.includes(scope)) scopes.push(scope);
  }
  if (!scopes.includes('openid')) {
    configError('scopes must include openid');
  }
  return {
    schemaVersion: OIDC_JOB_SERVICE_CONFIG_SCHEMA,
    projectId: raw.projectId,
    issuer: issuer.href,
    clientId: raw.clientId,
    audience: raw.audience,
    scopes,
    authorizationEndpoint: validateSameOriginEndpoint(raw.authorizationEndpoint, 'authorizationEndpoint', origin),
    tokenEndpoint: validateSameOriginEndpoint(raw.tokenEndpoint, 'tokenEndpoint', origin),
    redirectUri: validateRedirectUri(raw.redirectUri, origin),
  };
}

// Base64url without padding, implemented without Buffer or btoa so the same
// function runs in the browser and in the Node test environment.
const BASE64URL_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';

export function base64UrlEncode(bytes: Uint8Array): string {
  let result = '';
  for (let i = 0; i < bytes.length; i += 3) {
    const b0 = bytes[i];
    const hasB1 = i + 1 < bytes.length;
    const hasB2 = i + 2 < bytes.length;
    const b1 = hasB1 ? bytes[i + 1] : 0;
    const b2 = hasB2 ? bytes[i + 2] : 0;
    result += BASE64URL_ALPHABET[b0 >> 2];
    result += BASE64URL_ALPHABET[((b0 & 0x03) << 4) | (b1 >> 4)];
    result += hasB1 ? BASE64URL_ALPHABET[((b1 & 0x0f) << 2) | (b2 >> 6)] : '';
    result += hasB2 ? BASE64URL_ALPHABET[b2 & 0x3f] : '';
  }
  return result;
}

function randomUrlSafe(cryptoImpl: Crypto, byteLength = 32): string {
  if (!cryptoImpl || typeof cryptoImpl.getRandomValues !== 'function') {
    throw new Error('Browser crypto.getRandomValues is required for sign-in.');
  }
  const bytes = new Uint8Array(byteLength);
  cryptoImpl.getRandomValues(bytes);
  return base64UrlEncode(bytes);
}

export function generatePkceVerifier(cryptoImpl: Crypto = globalThis.crypto): string {
  const verifier = randomUrlSafe(cryptoImpl, 32);
  if (!PKCE_VERIFIER_PATTERN.test(verifier)) {
    throw new Error('Could not generate a valid PKCE code verifier.');
  }
  return verifier;
}

export function generateOidcState(cryptoImpl: Crypto = globalThis.crypto): string {
  return randomUrlSafe(cryptoImpl, 32);
}

export async function pkceS256Challenge(
  verifier: string,
  subtle: SubtleCrypto | undefined = globalThis.crypto?.subtle,
): Promise<string> {
  if (!subtle || typeof subtle.digest !== 'function') {
    throw new Error('Browser crypto.subtle is required for PKCE sign-in.');
  }
  const digest = await subtle.digest('SHA-256', new TextEncoder().encode(verifier) as BufferSource);
  return base64UrlEncode(new Uint8Array(digest));
}

export function buildAuthorizationUrl(
  config: RuntimeJobServiceConfig,
  params: { readonly state: string; readonly nonce: string; readonly codeChallenge: string },
  origin: string,
): string {
  const url = new URL(config.authorizationEndpoint, origin);
  url.searchParams.set('response_type', 'code');
  url.searchParams.set('client_id', config.clientId);
  url.searchParams.set('redirect_uri', config.redirectUri);
  url.searchParams.set('scope', config.scopes.join(' '));
  url.searchParams.set('state', params.state);
  url.searchParams.set('nonce', params.nonce);
  url.searchParams.set('code_challenge', params.codeChallenge);
  url.searchParams.set('code_challenge_method', 'S256');
  return url.toString();
}

async function exchangeAuthorizationCode(
  config: RuntimeJobServiceConfig,
  code: string,
  verifier: string,
  fetchImpl: typeof fetch,
): Promise<{ accessToken: string; expiresIn: number }> {
  const body = new URLSearchParams({
    grant_type: 'authorization_code',
    code,
    redirect_uri: config.redirectUri,
    client_id: config.clientId,
    code_verifier: verifier,
  });
  let response: Response;
  try {
    response = await fetchImpl(config.tokenEndpoint, {
      method: 'POST',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/x-www-form-urlencoded',
      },
      body: body.toString(),
      cache: 'no-store',
      credentials: 'same-origin',
      redirect: 'error',
    });
  } catch {
    throw new Error('token request could not be completed');
  }
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const providerError = isRecord(payload) && typeof payload.error === 'string'
      ? payload.error.replace(/[^A-Za-z0-9._~-]/g, '').slice(0, 80)
      : '';
    throw new Error(
      `token endpoint rejected the sign-in${providerError ? ` (${providerError})` : ` (HTTP ${response.status})`}`,
    );
  }
  if (!isRecord(payload)) throw new Error('token response is not valid JSON');
  const accessToken = payload.access_token;
  if (typeof accessToken !== 'string' || !/^\S+$/.test(accessToken)) {
    throw new Error('token response did not include an access token');
  }
  if (
    payload.token_type !== undefined
    && (typeof payload.token_type !== 'string' || payload.token_type.toLowerCase() !== 'bearer')
  ) {
    throw new Error('token response did not use the Bearer token type');
  }
  const expiresIn = payload.expires_in;
  if (typeof expiresIn !== 'number' || !Number.isFinite(expiresIn) || expiresIn <= 0) {
    throw new Error('token response did not include a positive expires_in');
  }
  return { accessToken, expiresIn };
}

function safeFetch(): typeof fetch | null {
  return typeof fetch === 'function' ? fetch.bind(globalThis) : null;
}

function setFailureReason(reason: string | null): void {
  if (typeof window === 'undefined') return;
  const record = window as unknown as Record<string, unknown>;
  if (reason === null) {
    delete record[OIDC_FAILURE_STATUS_KEY];
  } else {
    record[OIDC_FAILURE_STATUS_KEY] = reason;
  }
}

export function builtInJobServiceFailureReason(): string | null {
  if (typeof window === 'undefined') return null;
  const value = (window as unknown as Record<string, unknown>)[OIDC_FAILURE_STATUS_KEY];
  return typeof value === 'string' && value.trim() ? value : null;
}

function clearFailureReason(): void {
  setFailureReason(null);
}

function getSessionStorage(win: Window): Storage | null {
  try {
    return win.sessionStorage ?? null;
  } catch {
    return null;
  }
}

function readPendingSignIn(storage: Storage): PendingSignIn | null {
  try {
    const raw = storage.getItem(OIDC_JOB_SERVICE_STORAGE_KEY);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (
      !isRecord(parsed)
      || typeof parsed.verifier !== 'string'
      || !PKCE_VERIFIER_PATTERN.test(parsed.verifier)
      || typeof parsed.state !== 'string'
      || parsed.state.length < 16
      || typeof parsed.redirectUri !== 'string'
      || !parsed.redirectUri.startsWith('/') && !parsed.redirectUri.startsWith('https://')
    ) {
      return null;
    }
    return { verifier: parsed.verifier, state: parsed.state, redirectUri: parsed.redirectUri };
  } catch {
    return null;
  }
}

function clearPendingSignIn(storage: Storage): void {
  try {
    storage.removeItem(OIDC_JOB_SERVICE_STORAGE_KEY);
  } catch {
    // Removing a best-effort one-time record must not mask the auth result.
  }
}

function cleanCallbackParams(win: Window): void {
  const search = win.location?.search ?? '';
  if (!search) return;
  const params = new URLSearchParams(search);
  let changed = false;
  for (const key of CALLBACK_PARAMS) {
    if (params.has(key)) {
      params.delete(key);
      changed = true;
    }
  }
  if (!changed) return;
  const query = params.toString();
  const next = `${win.location.pathname || '/'}${query ? `?${query}` : ''}${win.location.hash || ''}`;
  try {
    win.history.replaceState(win.history.state ?? null, '', next);
  } catch {
    // The callback query is still removed from the app state even if history
    // replacement is unavailable in a restricted browser.
  }
}

function hasCallbackParams(win: Window): boolean {
  const search = win.location?.search ?? '';
  if (!search) return false;
  const params = new URLSearchParams(search);
  return params.has('code') || params.has('error') || params.has('state');
}

function errorMessage(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  return raw.replace(/\s+/g, ' ').trim().slice(0, 240) || 'unknown error';
}

function signInFailure(reason: string): string {
  return `Job service sign-in failed: ${reason}. Reload the page to try again.`;
}

async function loadRuntimeConfig(
  origin: string,
  fetchImpl: typeof fetch,
): Promise<RuntimeJobServiceConfig | null> {
  let response: Response;
  try {
    response = await fetchImpl(OIDC_JOB_SERVICE_CONFIG_PATH, {
      cache: 'no-store',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
      redirect: 'error',
    });
  } catch {
    throw new JobServiceConfigError(
      `Job service config request failed. Check ${OIDC_JOB_SERVICE_CONFIG_PATH}.`,
    );
  }
  if (response.status === 404) return null;
  if (!response.ok) {
    throw new JobServiceConfigError(`Job service config request failed (HTTP ${response.status}).`);
  }
  let raw: unknown;
  try {
    raw = await response.json();
  } catch {
    throw new JobServiceConfigError('Job service config is not valid JSON.');
  }
  return parseRuntimeJobServiceConfig(raw, origin);
}

function hostAdapterPresent(win: Window): boolean {
  const value = (win as unknown as { aeroforgeJobService?: unknown }).aeroforgeJobService;
  return value !== undefined && value !== null;
}

async function completeCallback(
  win: Window,
  config: RuntimeJobServiceConfig,
  storage: Storage,
  fetchImpl: typeof fetch,
  now: () => number,
): Promise<void> {
  const params = new URLSearchParams(win.location.search);
  const providerError = params.get('error');
  const state = params.get('state');
  const code = params.get('code');
  const pending = readPendingSignIn(storage);
  // The pending verifier/state is single-use. Consume it even when the
  // callback is rejected so a replayed callback cannot be retried.
  clearPendingSignIn(storage);
  cleanCallbackParams(win);

  let failure: string | null = null;
  if (!pending) {
    failure = signInFailure('no pending sign-in state was found');
  } else if (typeof state !== 'string' || state !== pending.state) {
    failure = signInFailure('callback state did not match the pending sign-in');
  } else if (pending.redirectUri !== config.redirectUri) {
    failure = signInFailure('saved sign-in session does not match the current job service configuration');
  } else if ((win.location.pathname || '/') !== new URL(config.redirectUri).pathname) {
    failure = signInFailure('callback path does not match the configured redirect URI');
  } else if (providerError !== null) {
    const safeError = providerError.replace(/[^A-Za-z0-9._~-]/g, '').slice(0, 80) || 'an error';
    failure = signInFailure(`identity provider returned ${safeError}`);
  } else if (typeof code !== 'string' || !code || /\s/.test(code)) {
    failure = signInFailure('callback did not include an authorization code');
  } else {
    try {
      const token = await exchangeAuthorizationCode(config, code, pending.verifier, fetchImpl);
      if (hostAdapterPresent(win)) return;
      const expiresAt = now() + token.expiresIn * 1000;
      const accessToken = token.accessToken;
      (win as unknown as { aeroforgeJobService?: unknown }).aeroforgeJobService = {
        projectId: config.projectId,
        getAccessToken: () => {
          if (now() >= expiresAt) {
            throw new Error('Sign-in expired. Reload and sign in again.');
          }
          return accessToken;
        },
      };
    } catch (error) {
      failure = signInFailure(errorMessage(error));
    }
  }
  setFailureReason(failure);
}

async function initializeInner(options: InitializeOidcOptions): Promise<void> {
  clearFailureReason();
  if (typeof window === 'undefined') return;
  const win = window;
  if (hostAdapterPresent(win)) return;

  const origin = win.location?.origin;
  if (typeof origin !== 'string' || !origin) {
    setFailureReason('Job service sign-in is unavailable: the browser origin is missing.');
    return;
  }
  const fetchImpl = options.fetchImpl ?? safeFetch();
  if (!fetchImpl) {
    setFailureReason('Job service sign-in is unavailable: browser fetch is missing.');
    return;
  }
  const storage = getSessionStorage(win);
  if (!storage) {
    setFailureReason('Job service sign-in is unavailable: browser session storage is blocked.');
    if (hasCallbackParams(win)) cleanCallbackParams(win);
    return;
  }

  let config: RuntimeJobServiceConfig | null;
  try {
    config = await loadRuntimeConfig(origin, fetchImpl);
  } catch (error) {
    setFailureReason(errorMessage(error));
    if (hasCallbackParams(win)) cleanCallbackParams(win);
    return;
  }
  if (config === null) {
    // No runtime config: keep the default "not configured" fail-closed state
    // so host deployments and tests without a config file are unchanged.
    if (hasCallbackParams(win)) cleanCallbackParams(win);
    return;
  }

  const params = new URLSearchParams(win.location.search);
  const pendingForDetection = readPendingSignIn(storage);
  const isCallback = params.has('code')
    || params.has('error')
    || (params.has('state') && pendingForDetection !== null);
  if (isCallback) {
    await completeCallback(win, config, storage, fetchImpl, options.now ?? Date.now);
    return;
  }

  const cryptoImpl = options.cryptoImpl ?? globalThis.crypto;
  let verifier: string;
  let state: string;
  let nonce: string;
  let codeChallenge: string;
  try {
    verifier = generatePkceVerifier(cryptoImpl);
    state = generateOidcState(cryptoImpl);
    nonce = generateOidcState(cryptoImpl);
    codeChallenge = await pkceS256Challenge(verifier, cryptoImpl?.subtle);
  } catch (error) {
    setFailureReason(signInFailure(errorMessage(error)));
    return;
  }
  const pending: PendingSignIn = {
    verifier,
    state,
    redirectUri: config.redirectUri,
  };
  try {
    storage.setItem(OIDC_JOB_SERVICE_STORAGE_KEY, JSON.stringify(pending));
  } catch {
    setFailureReason(signInFailure('browser session storage is unavailable'));
    return;
  }
  const authorizationUrl = buildAuthorizationUrl(
    config,
    { state, nonce, codeChallenge },
    origin,
  );
  try {
    win.location.assign(authorizationUrl);
  } catch (error) {
    clearPendingSignIn(storage);
    setFailureReason(signInFailure(`could not redirect to the identity provider: ${errorMessage(error)}`));
  }
}

export async function initializeBuiltInOidcJobService(
  options: InitializeOidcOptions = {},
): Promise<void> {
  try {
    await initializeInner(options);
  } catch (error) {
    setFailureReason(signInFailure(errorMessage(error)));
  }
}
