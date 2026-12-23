// Shared browser state between the CAD Studio, CAD job, Geometry, and Export
// panels. Everything here is SSR-safe and fails closed on corrupt storage.
//
// Artifact bytes are never stored in localStorage: only the manifest
// descriptor (names, sizes, SHA-256) is saved. Downloads always refetch from
// the same-origin job API and verify the manifest hash in the browser.

import {
  isValidArtifactName,
  parseArtifactDescriptor,
  parseJobError,
  type ArtifactDescriptorV1,
} from './jobContract';

export const LATEST_CAD_JOB_STORAGE_KEY = 'aeroforge.cad.latestJob.v1' as const;
export const LATEST_CAD_SKETCH_STORAGE_KEY = 'aeroforge.cad.latestSketch.v1' as const;
export const CAD_JOB_CHANGE_EVENT = 'aeroforge-cad-job-change' as const;
export const CAD_SKETCH_CHANGE_EVENT = 'aeroforge-cad-sketch-change' as const;

const JOB_ID_PATTERN = /^[A-Za-z0-9_-]{8,128}$/;
const SHA256_PATTERN = /^[0-9a-f]{64}$/i;
const PARAMETER_KEY_PATTERN = /^[a-z][a-z0-9_]{0,63}$/;
const MAX_PARAMETERS = 16;

export interface LatestCadJobRequest {
  template?: string;
  parameters?: Record<string, number>;
}

export interface LatestCadJob {
  jobId: string;
  descriptor: ArtifactDescriptorV1;
  completedAt: number;
  request?: LatestCadJobRequest;
}

export interface VerifiedArtifact {
  name: string;
  blob: Blob;
  sha256: string;
  verified: true;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function storageAvailable(): boolean {
  return typeof window !== 'undefined' && typeof window.localStorage !== 'undefined';
}

function parseRequestParameters(value: unknown): Record<string, number> | null | undefined {
  if (value === undefined) return undefined;
  if (!isRecord(value)) return null;
  const entries = Object.entries(value);
  if (entries.length > MAX_PARAMETERS) return null;
  const parsed: Record<string, number> = {};
  for (const [key, item] of entries) {
    if (!PARAMETER_KEY_PATTERN.test(key)) return null;
    if (typeof item !== 'number' || !Number.isFinite(item)) return null;
    parsed[key] = item;
  }
  return parsed;
}

export function parseLatestCadJob(value: unknown): LatestCadJob | null {
  if (!isRecord(value)) return null;
  const { jobId, descriptor, completedAt, request } = value;
  if (typeof jobId !== 'string' || !JOB_ID_PATTERN.test(jobId)) return null;
  if (typeof completedAt !== 'number' || !Number.isFinite(completedAt) || completedAt < 0) return null;
  const parsedDescriptor = parseArtifactDescriptor(descriptor as Record<string, unknown>);
  if (!parsedDescriptor) return null;
  let parsedRequest: LatestCadJobRequest | undefined;
  if (request !== undefined) {
    if (!isRecord(request)) return null;
    const next: LatestCadJobRequest = {};
    if (request.template !== undefined) {
      if (typeof request.template !== 'string' || request.template.length > 128) return null;
      next.template = request.template;
    }
    const parameters = parseRequestParameters(request.parameters);
    if (parameters === null) return null;
    if (parameters !== undefined) next.parameters = parameters;
    parsedRequest = next;
  }
  return {
    jobId,
    descriptor: parsedDescriptor,
    completedAt,
    ...(parsedRequest ? { request: parsedRequest } : {}),
  };
}

export function clearLatestCadJob(): void {
  if (!storageAvailable()) return;
  try {
    window.localStorage.removeItem(LATEST_CAD_JOB_STORAGE_KEY);
  } catch {
    // Storage can be blocked or full; clearing is best effort.
  }
  window.dispatchEvent(new Event(CAD_JOB_CHANGE_EVENT));
}

export function publishLatestCadJob(record: LatestCadJob): boolean {
  if (!storageAvailable()) return false;
  const parsed = parseLatestCadJob(record);
  if (!parsed) return false;
  try {
    window.localStorage.setItem(LATEST_CAD_JOB_STORAGE_KEY, JSON.stringify(parsed));
  } catch {
    return false;
  }
  window.dispatchEvent(new Event(CAD_JOB_CHANGE_EVENT));
  return true;
}

export function readLatestCadJob(): LatestCadJob | null {
  if (!storageAvailable()) return null;
  try {
    const raw = window.localStorage.getItem(LATEST_CAD_JOB_STORAGE_KEY);
    if (!raw) return null;
    return parseLatestCadJob(JSON.parse(raw));
  } catch {
    return null;
  }
}

export function subscribeLatestCadJob(listener: () => void): () => void {
  if (typeof window === 'undefined') return () => {};
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === LATEST_CAD_JOB_STORAGE_KEY) listener();
  };
  window.addEventListener(CAD_JOB_CHANGE_EVENT, listener);
  window.addEventListener('storage', onStorage);
  return () => {
    window.removeEventListener(CAD_JOB_CHANGE_EVENT, listener);
    window.removeEventListener('storage', onStorage);
  };
}

export function readLatestSketchRaw(): string | null {
  if (!storageAvailable()) return null;
  try {
    return window.localStorage.getItem(LATEST_CAD_SKETCH_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function subscribeLatestSketch(listener: () => void): () => void {
  if (typeof window === 'undefined') return () => {};
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === LATEST_CAD_SKETCH_STORAGE_KEY) listener();
  };
  window.addEventListener(CAD_SKETCH_CHANGE_EVENT, listener);
  window.addEventListener('storage', onStorage);
  return () => {
    window.removeEventListener(CAD_SKETCH_CHANGE_EVENT, listener);
    window.removeEventListener('storage', onStorage);
  };
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export async function sha256BlobHex(blob: Blob): Promise<string> {
  if (typeof globalThis.crypto === 'undefined' || !globalThis.crypto.subtle) {
    throw new Error('Browser crypto.subtle is required to hash artifacts.');
  }
  const digest = await globalThis.crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

export function saveBlob(blob: Blob, name: string): void {
  if (typeof document === 'undefined') return;
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

/**
 * Fetch one manifest-declared artifact from the same-origin job API and verify
 * its SHA-256 against the descriptor. Throws with a readable message on API
 * failure, missing browser hashing support, or a hash mismatch.
 */
export type ArtifactHeadersProvider = () =>
  | Promise<Record<string, string>>
  | Record<string, string>;

export async function downloadVerifiedArtifact(
  jobId: string,
  name: string,
  expectedSha256: string,
  fetchImpl: typeof fetch = fetch,
  headersProvider?: ArtifactHeadersProvider,
): Promise<VerifiedArtifact> {
  if (typeof jobId !== 'string' || !JOB_ID_PATTERN.test(jobId)) {
    throw new Error('Job id is invalid.');
  }
  if (!isValidArtifactName(name)) {
    throw new Error('Artifact name is invalid.');
  }
  if (typeof expectedSha256 !== 'string' || !SHA256_PATTERN.test(expectedSha256)) {
    throw new Error('Expected artifact SHA-256 is invalid.');
  }
  const url = `/v1/jobs/${encodeURIComponent(jobId)}/artifacts/${encodeURIComponent(name)}`;
  const init: RequestInit = { method: 'GET' };
  if (headersProvider) {
    const headers = await headersProvider();
    if (Object.keys(headers).length > 0) init.headers = headers;
  }
  const response = await fetchImpl(url, init);
  if (!response.ok) {
    let detail = '';
    try {
      const text = await response.text();
      if (text) {
        try {
          const parsed = parseJobError(JSON.parse(text) as unknown);
          detail = parsed.detail;
        } catch {
          detail = text.slice(0, 200);
        }
      }
    } catch {
      // Keep the status code message when the body cannot be read.
    }
    throw new Error(`Job service returned ${response.status}${detail ? `: ${detail}` : ''}`);
  }
  const blob = await response.blob();
  const actual = await sha256BlobHex(blob);
  if (actual !== expectedSha256.toLowerCase()) {
    throw new Error(`Hash mismatch for ${name}: the downloaded bytes do not match the manifest.`);
  }
  return { name, blob, sha256: actual, verified: true };
}
