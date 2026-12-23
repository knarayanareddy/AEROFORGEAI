import { afterEach, describe, expect, it, vi } from 'vitest';
import { JOB_AUTH_HEADER, PROJECT_SCOPE_HEADER } from './jobContract';
import type { JobServiceResolution } from './jobService';
import {
  CAD_EDITOR_SCHEMA,
  applyCadEditorEdit,
  closeCadEditorSession,
  exportCadEditorSession,
  getCadEditorReady,
  getCadEditorSession,
  openCadEditorSession,
  pickCadEditorArtifact,
} from './cadEditorService';

const projectId = '11111111-1111-4111-8111-111111111111';
const jobId = 'cad-job-1234567890';
const sessionId = 'session-1234567890';
const sha = 'a'.repeat(64);

const hostResolution: JobServiceResolution = {
  mode: 'oidc-host',
  configured: true,
  projectId,
  getAccessToken: async () => 'header.payload.signature',
};

afterEach(() => {
  vi.unstubAllGlobals();
});

function jsonResponse(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
  } as Response;
}

describe('cad editor service client', () => {
  it('calls the same-origin ready route with host adapter headers', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchStub = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return jsonResponse({
        schema: CAD_EDITOR_SCHEMA,
        enabled: true,
        available: true,
        editor_version: '2026.52',
        reason: null,
      });
    });
    const ready = await getCadEditorReady(hostResolution, fetchStub as unknown as typeof fetch);
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe('/v1/cad/editor/ready');
    expect(calls[0].init?.method).toBe('GET');
    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers[JOB_AUTH_HEADER]).toBe('Bearer header.payload.signature');
    expect(headers[PROJECT_SCOPE_HEADER]).toBe(projectId);
    expect(ready).toEqual({
      schema: CAD_EDITOR_SCHEMA,
      enabled: true,
      available: true,
      editorVersion: '2026.52',
      reason: null,
    });
  });

  it('sends no request when the host adapter is unavailable', async () => {
    const fetchStub = vi.fn();
    const unavailable: JobServiceResolution = {
      mode: 'unavailable',
      configured: false,
      reason: 'Job service is not configured.',
    };
    await expect(
      getCadEditorReady(unavailable, fetchStub as unknown as typeof fetch),
    ).rejects.toThrow(/not configured/i);
    expect(fetchStub).not.toHaveBeenCalled();
  });

  it('rejects a malformed schema response', async () => {
    const fetchStub = vi.fn(async () => jsonResponse({ schema: 'wrong', enabled: true, available: true }));
    await expect(
      getCadEditorReady(hostResolution, fetchStub as unknown as typeof fetch),
    ).rejects.toThrow(/unexpected readiness response/i);
  });

  it('reports API error details from the response body', async () => {
    const fetchStub = vi.fn(async () => jsonResponse({ detail: 'role authorization failed' }, 403));
    await expect(
      getCadEditorReady(hostResolution, fetchStub as unknown as typeof fetch),
    ).rejects.toThrow(/403: role authorization failed/);
  });

  it('uses no auth headers through the local dev proxy', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchStub = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return jsonResponse({
        schema: CAD_EDITOR_SCHEMA,
        enabled: false,
        available: false,
        editor_version: null,
        reason: 'CAD editor sidecar is not configured.',
      });
    });
    const proxy: JobServiceResolution = { mode: 'local-proxy', configured: false };
    const ready = await getCadEditorReady(proxy, fetchStub as unknown as typeof fetch);
    expect(ready.enabled).toBe(false);
    expect(calls[0].init?.headers).toBeUndefined();
  });

  it('opens a session, reads state, edits, exports and closes', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const responses = [
      jsonResponse({
        schema: CAD_EDITOR_SCHEMA,
        sessionId,
        jobId,
        artifactName: 'part.step',
        artifactSha256: sha,
        editor: { version: '2026.52' },
      }, 201),
      jsonResponse({
        schema: CAD_EDITOR_SCHEMA,
        sessionId,
        jobId,
        artifactName: 'part.step',
        state: { document_id: 1, revision: 2 },
      }),
      jsonResponse({ schema: CAD_EDITOR_SCHEMA, sessionId, ok: true, result: { handles: ['63'] } }),
      jsonResponse({
        schema: CAD_EDITOR_SCHEMA,
        sessionId,
        format: 'step',
        name: 'export.step',
        bytes: 1234,
        sha256: 'b'.repeat(64),
        sourceArtifactSha256: sha,
        changed: true,
      }, 201),
      jsonResponse({ schema: CAD_EDITOR_SCHEMA, sessionId, closed: true }),
    ];
    const fetchStub = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return responses.shift()!;
    });

    const session = await openCadEditorSession(jobId, 'part.step', hostResolution, fetchStub as unknown as typeof fetch);
    expect(session.sessionId).toBe(sessionId);
    expect(session.editorVersion).toBe('2026.52');

    const state = await getCadEditorSession(sessionId, hostResolution, fetchStub as unknown as typeof fetch);
    expect(state.state).toEqual({ document_id: 1, revision: 2 });

    const edit = await applyCadEditorEdit(
      sessionId,
      { op: 'transform', handles: ['63'], action: 'move', vector: [10, 0] },
      hostResolution,
      fetchStub as unknown as typeof fetch,
    );
    expect(edit.ok).toBe(true);

    const exported = await exportCadEditorSession(sessionId, 'step', hostResolution, fetchStub as unknown as typeof fetch);
    expect(exported.changed).toBe(true);

    const closed = await closeCadEditorSession(sessionId, hostResolution, fetchStub as unknown as typeof fetch);
    expect(closed.closed).toBe(true);

    expect(calls.map((call) => [call.init?.method, call.url])).toEqual([
      ['POST', '/v1/cad/editor/sessions'],
      ['GET', `/v1/cad/editor/sessions/${sessionId}`],
      ['POST', `/v1/cad/editor/sessions/${sessionId}/edits`],
      ['POST', `/v1/cad/editor/sessions/${sessionId}/export`],
      ['DELETE', `/v1/cad/editor/sessions/${sessionId}`],
    ]);
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({ jobId, artifactName: 'part.step' });
    expect(JSON.parse(String(calls[2].init?.body))).toEqual({
      op: 'transform',
      handles: ['63'],
      action: 'move',
      vector: [10, 0],
    });
    expect(JSON.parse(String(calls[3].init?.body))).toEqual({ format: 'step' });
    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers['Content-Type']).toBe('application/json');
    expect(headers[JOB_AUTH_HEADER]).toBe('Bearer header.payload.signature');
  });

  it('rejects an unsupported edit before sending it', async () => {
    const fetchStub = vi.fn();
    await expect(
      applyCadEditorEdit(
        sessionId,
        { op: 'transform', handles: [], action: 'move', vector: [1, 1] },
        hostResolution,
        fetchStub as unknown as typeof fetch,
      ),
    ).rejects.toThrow(/entity handle/i);
    await expect(
      applyCadEditorEdit(
        sessionId,
        { op: 'transform', handles: ['63'], action: 'move', vector: [Number.NaN, 0] },
        hostResolution,
        fetchStub as unknown as typeof fetch,
      ),
    ).rejects.toThrow(/finite numbers/i);
    expect(fetchStub).not.toHaveBeenCalled();
  });

  it('picks the first available editable artifact in preference order', () => {
    const descriptor = {
      manifest: 'manifest.json' as const,
      artifacts: [
        { name: 'geometry-qa.json', media_type: 'application/json', bytes: 1, sha256: sha },
        { name: 'wedge.dxf', media_type: 'image/vnd.dxf', bytes: 1, sha256: 'c'.repeat(64) },
        { name: 'wedge.step', media_type: 'model/step', bytes: 1, sha256: 'd'.repeat(64) },
      ],
    };
    expect(pickCadEditorArtifact(descriptor)).toEqual({ name: 'wedge.step', sha256: 'd'.repeat(64) });
    expect(pickCadEditorArtifact({ manifest: 'manifest.json', artifacts: [] })).toBeNull();
    expect(pickCadEditorArtifact(null)).toBeNull();
  });
});
