// Same-origin job service wiring for the browser panels.
//
// A deployed host supplies `window.aeroforgeJobService` before the app starts.
// The adapter returns the signed-in OIDC access token on demand and names the
// project scope. The app never stores the token and never accepts an API origin
// from configuration: all calls stay on the same-origin `/v1` path.
//
// The demo build keeps the existing local-dev-proxy behavior when no adapter is
// present. The production build fails closed unless a valid adapter is present.

import { isProductionProfile } from '../config/productionProfile';
import {
  JOB_AUTH_HEADER,
  PROJECT_SCOPE_HEADER,
  type JobStateV1,
  type SubmitReceiptV1,
} from './jobContract';
import {
  builtInJobServiceFailureReason,
  initializeBuiltInOidcJobService,
} from './oidcJobService';
import { SseTransport, type ArtifactResult, type JobTransport } from './jobTransports';

export const JOB_SERVICE_HOST_GLOBAL = 'aeroforgeJobService' as const;

declare global {
  interface Window {
    aeroforgeJobService?: unknown;
  }
}

export interface JobServiceHostConfig {
  readonly projectId: string;
  readonly getAccessToken: () => string | Promise<string>;
}

export type JobServiceMode = 'local-proxy' | 'oidc-host' | 'unavailable';

export interface JobServiceResolution {
  mode: JobServiceMode;
  configured: boolean;
  projectId?: string;
  getAccessToken?: () => string | Promise<string>;
  reason?: string;
}

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const BEARER_TOKEN_PATTERN = /^\S+$/;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function unavailable(reason: string): JobServiceResolution {
  return { mode: 'unavailable', configured: false, reason };
}

function hostConfig(): unknown {
  if (typeof window === 'undefined') return undefined;
  return window.aeroforgeJobService;
}

/**
 * Prepare the production job adapter before React renders. Demo builds do
 * nothing. A host-provided `window.aeroforgeJobService` (valid or malformed)
 * always takes precedence and is never replaced. Otherwise the built-in
 * same-origin OIDC + PKCE adapter reads `/job-service-config.json`.
 */
export async function initializeJobService(
  options: { readonly production?: boolean } = {},
): Promise<void> {
  const production = options.production ?? isProductionProfile;
  if (!production) return;
  const raw = hostConfig();
  if (raw !== undefined && raw !== null) return;
  await initializeBuiltInOidcJobService();
}

export function resolveJobService(
  production: boolean = isProductionProfile,
): JobServiceResolution {
  const raw = hostConfig();
  if (raw === undefined || raw === null) {
    if (production) {
      const builtInFailure = builtInJobServiceFailureReason();
      if (builtInFailure) return unavailable(builtInFailure);
      return unavailable(
        'Job service is not configured. Provide /job-service-config.json or a same-origin host adapter.',
      );
    }
    return { mode: 'local-proxy', configured: false };
  }
  if (!isRecord(raw)) {
    return unavailable('Job service host adapter is invalid.');
  }
  const { projectId, getAccessToken } = raw;
  if (typeof projectId !== 'string' || !UUID_PATTERN.test(projectId)) {
    return unavailable('Job service host adapter needs a valid project UUID.');
  }
  if (typeof getAccessToken !== 'function') {
    return unavailable('Job service host adapter needs a token provider function.');
  }
  return {
    mode: 'oidc-host',
    configured: true,
    projectId,
    getAccessToken: () => (getAccessToken as () => string | Promise<string>).call(raw),
  };
}

async function bearerToken(resolution: JobServiceResolution): Promise<string> {
  if (!resolution.getAccessToken || !resolution.projectId) {
    throw new Error('Job service host adapter is incomplete.');
  }
  let token: unknown;
  try {
    token = await resolution.getAccessToken();
  } catch (error) {
    throw new Error(
      `Job service sign-in failed: ${error instanceof Error ? error.message : String(error)}`,
    );
  }
  if (typeof token !== 'string' || !BEARER_TOKEN_PATTERN.test(token)) {
    throw new Error('Job service bearer token is empty or malformed.');
  }
  return token;
}

/**
 * Headers for same-origin job API calls outside SseTransport: the prompt parser
 * and manifest artifact downloads. The demo proxy needs no browser headers;
 * malformed or missing production wiring throws before any request is sent.
 */
export async function jobServiceAuthHeaders(
  resolution: JobServiceResolution = resolveJobService(),
): Promise<Record<string, string>> {
  if (resolution.mode === 'unavailable') {
    throw new Error(resolution.reason ?? 'Job service is not configured.');
  }
  if (resolution.mode === 'local-proxy') return {};
  const token = await bearerToken(resolution);
  return {
    [JOB_AUTH_HEADER]: `Bearer ${token}`,
    [PROJECT_SCOPE_HEADER]: resolution.projectId as string,
  };
}

class UnavailableJobTransport implements JobTransport {
  readonly kind = 'engine' as const;

  constructor(private readonly reason: string) {}

  private reject<T>(): Promise<T> {
    return Promise.reject(new Error(this.reason));
  }

  submit(): Promise<SubmitReceiptV1> {
    return this.reject();
  }

  status(): Promise<JobStateV1> {
    return this.reject();
  }

  cancel(): Promise<void> {
    return this.reject();
  }

  subscribe(): () => void {
    return () => {};
  }

  result(): Promise<unknown> {
    return this.reject();
  }

  artifact(): Promise<ArtifactResult> {
    return this.reject();
  }
}

export function createJobServiceTransport(
  resolution: JobServiceResolution = resolveJobService(),
): JobTransport {
  if (resolution.mode === 'oidc-host' && resolution.projectId && resolution.getAccessToken) {
    return new SseTransport('/v1', {
      token: resolution.getAccessToken,
      projectId: resolution.projectId,
    });
  }
  if (resolution.mode === 'local-proxy') {
    return new SseTransport('/v1');
  }
  return new UnavailableJobTransport(resolution.reason ?? 'Job service is not configured.');
}

