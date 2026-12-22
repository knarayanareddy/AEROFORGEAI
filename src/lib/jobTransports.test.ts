import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import {
  JOB_AUTH_HEADER,
  JOB_CONTRACT_VERSION,
  PROJECT_SCOPE_HEADER,
} from './jobContract';
import { SseTransport, WorkerTransport } from './jobTransports';
import type { JobEventV1 } from './jobContract';

const sha = 'b'.repeat(64);
const projectId = '11111111-1111-4111-8111-111111111111';
const openapi = readFileSync(
  resolve(import.meta.dirname, '..', '..', 'openapi', 'aeroforge-v1.yaml'),
  'utf8',
);
const receipt = { id: 'job123456', status: 'queued', events_url: '/v1/jobs/job123456/events' };
const su2Request = {
  schema: JOB_CONTRACT_VERSION as typeof JOB_CONTRACT_VERSION,
  engine: 'su2-wedge' as const,
  parameters: { kind: 'wedge' as const, mach: 5.5, theta_deg: 10, target_mesh_size_m: 0.04 },
};
const browserRequest = {
  schema: JOB_CONTRACT_VERSION as typeof JOB_CONTRACT_VERSION,
  engine: 'browser-euler' as const,
  parameters: { mach: 5.5, altitudeM: 27_000, wedgeAngleDeg: 10, materialId: 'c-c' },
};

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

class FakeEventSource {
  closed = false;
  listeners = new Map<string, Set<EventListener>>();
  constructor(public readonly url: string) {}
  addEventListener(type: string, listener: EventListener): void {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(listener);
  }
  removeEventListener(type: string, listener: EventListener): void {
    this.listeners.get(type)?.delete(listener);
  }
  close(): void { this.closed = true; }
  emit(type: string, data: unknown, id: string): void {
    for (const listener of this.listeners.get(type) ?? []) {
      listener({ type, lastEventId: id, data: JSON.stringify(data) } as unknown as MessageEvent<string>);
    }
  }
}

class FakeWorker {
  onmessage: ((e: MessageEvent) => void) | null = null;
  onerror: ((e: ErrorEvent) => void) | null = null;
  posted: unknown[] = [];
  terminated = false;
  postMessage(message: unknown): void { this.posted.push(message); }
  terminate(): void { this.terminated = true; }
  emit(message: unknown): void { this.onmessage?.({ data: message } as MessageEvent); }
}

describe('SseTransport', () => {
  it('submits through a relative URL with a body-bound idempotency key', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return jsonResponse(receipt, 202);
    });
    const transport = new SseTransport('/v1', { fetchImpl: fetchImpl as unknown as typeof fetch });
    const result = await transport.submit(su2Request);
    expect(result).toEqual(receipt);
    expect(calls[0].url).toBe('/v1/jobs');
    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers['Idempotency-Key']).toMatch(/^[0-9a-f]{64}$/);
    const expected = Array.from(
      new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(calls[0].init?.body as string))),
      (b) => b.toString(16).padStart(2, '0'),
    ).join('');
    expect(headers['Idempotency-Key']).toBe(expected);
    expect(JSON.parse(calls[0].init?.body as string)).toEqual({
      engine: 'su2-wedge',
      request: { kind: 'wedge', mach: 5.5, theta_deg: 10, target_mesh_size_m: 0.04 },
    });
    expect(calls[0].init?.body).not.toContain('command');
    expect(calls[0].init?.body).not.toContain('localhost');
  });

  it('sends OIDC bearer auth and explicit project scope on production requests', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const token = vi.fn(async () => 'header.payload.signature');
    const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url.endsWith('/jobs')) return jsonResponse(receipt, 202);
      if (url.endsWith('/cancel')) return jsonResponse({ id: 'job123456', status: 'cancelled' });
      if (url.endsWith('/jobs/job123456')) {
        return jsonResponse({
          id: 'job123456', status: 'queued', engine: 'su2-wedge', request: {}, created: 1, updated: 2, error: null,
        });
      }
      return new Response('artifact bytes', { status: 200 });
    });
    const transport = new SseTransport('/v1', {
      fetchImpl: fetchImpl as unknown as typeof fetch,
      token,
      projectId,
    });
    await transport.submit(su2Request);
    await transport.status('job123456');
    await transport.cancel('job123456');
    await transport.artifact('job123456', 'manifest.json');
    expect(token).toHaveBeenCalledTimes(4);
    for (const call of calls) {
      const headers = call.init?.headers as Record<string, string>;
      expect(headers[JOB_AUTH_HEADER]).toBe('Bearer header.payload.signature');
      expect(headers[PROJECT_SCOPE_HEADER]).toBe(projectId);
    }
  });

  it('fails closed when production auth scope is incomplete or malformed', () => {
    expect(() => new SseTransport('/v1', { token: 'abc' }))
      .toThrow('requires token and projectId together');
    expect(() => new SseTransport('/v1', { projectId }))
      .toThrow('requires token and projectId together');
    expect(() => new SseTransport('/v1', { token: 'abc', projectId: 'not-a-uuid' }))
      .toThrow('projectId must be a UUID');
    expect(() => new SseTransport('/v1', { token: 'bad token', projectId }))
      .toThrow('bearer token is empty or malformed');
  });

  it('refuses an empty token from a provider before sending', async () => {
    const fetchImpl = vi.fn();
    const transport = new SseTransport('/v1', {
      fetchImpl: fetchImpl as unknown as typeof fetch,
      token: () => '',
      projectId,
    });
    await expect(transport.status('job123456')).rejects.toThrow('bearer token is empty or malformed');
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it('streams production events with fetch auth headers', async () => {
    let seen: RequestInit | undefined;
    const fetchImpl = vi.fn(async (_url: string, init?: RequestInit) => {
      seen = init;
      return new Response(
        'id: 7\nevent: running\ndata: {"stage":"solve"}\n\n' +
        'id: 8\nevent: future-event\ndata: {}\n\n',
        { status: 200 },
      );
    });
    const transport = new SseTransport('/v1', {
      fetchImpl: fetchImpl as unknown as typeof fetch,
      token: 'header.payload.signature',
      projectId,
    });
    const received: JobEventV1[] = [];
    let stop: (() => void) | undefined;
    const first = new Promise<void>((resolve, reject) => {
      stop = transport.subscribe('job123456', 6, (record) => {
        received.push(record);
        if (record.event === 'running') resolve();
      });
      setTimeout(() => reject(new Error('stream timeout')), 500);
    });
    await first;
    stop?.();
    expect(received).toHaveLength(1);
    expect(received[0]).toMatchObject({ id: 7, event: 'running', data: { stage: 'solve' } });
    const headers = seen?.headers as Record<string, string>;
    expect(headers[JOB_AUTH_HEADER]).toBe('Bearer header.payload.signature');
    expect(headers[PROJECT_SCOPE_HEADER]).toBe(projectId);
    expect(fetchImpl).toHaveBeenCalledWith(
      '/v1/jobs/job123456/events?last_event_id=6',
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
  });

  it('reconnects a dropped production stream from the last event id', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (calls.length === 1) {
        return new Response('id: 7\nevent: running\ndata: {"stage":"solve"}\n\n', { status: 200 });
      }
      return new Response(
        'id: 7\nevent: running\ndata: {"stage":"solve"}\n\n' +
        'id: 8\nevent: succeeded\ndata: {}\n\n',
        { status: 200 },
      );
    });
    const transport = new SseTransport('/v1', {
      fetchImpl: fetchImpl as unknown as typeof fetch,
      token: 'header.payload.signature',
      projectId,
      reconnectDelayMs: 1,
    });
    const received: JobEventV1[] = [];
    let stop: (() => void) | undefined;
    await new Promise<void>((resolve, reject) => {
      stop = transport.subscribe('job123456', 6, (record) => {
        received.push(record);
        if (record.event === 'succeeded') resolve();
      });
      setTimeout(() => reject(new Error('stream timeout')), 500);
    });
    stop?.();
    expect(calls.map((call) => call.url)).toEqual([
      '/v1/jobs/job123456/events?last_event_id=6',
      '/v1/jobs/job123456/events?last_event_id=7',
    ]);
    expect(received.map((record) => record.id)).toEqual([7, 8]);
    for (const call of calls) {
      const headers = call.init?.headers as Record<string, string>;
      expect(headers[JOB_AUTH_HEADER]).toBe('Bearer header.payload.signature');
      expect(headers[PROJECT_SCOPE_HEADER]).toBe(projectId);
    }
  });

  it('retries a failed production stream fetch from the last event id', async () => {
    const calls: string[] = [];
    const fetchImpl = vi.fn(async (url: string) => {
      calls.push(url);
      if (calls.length === 1) throw new TypeError('network down');
      return new Response('id: 9\nevent: succeeded\ndata: {}\n\n', { status: 200 });
    });
    const transport = new SseTransport('/v1', {
      fetchImpl: fetchImpl as unknown as typeof fetch,
      token: 'header.payload.signature',
      projectId,
      reconnectDelayMs: 1,
    });
    let stop: (() => void) | undefined;
    await new Promise<void>((resolve, reject) => {
      stop = transport.subscribe('job123456', 8, (record) => {
        if (record.id === 9) resolve();
      });
      setTimeout(() => reject(new Error('stream timeout')), 500);
    });
    stop?.();
    expect(calls).toEqual([
      '/v1/jobs/job123456/events?last_event_id=8',
      '/v1/jobs/job123456/events?last_event_id=8',
    ]);
  });

  it('does not reconnect a production stream after an auth rejection', async () => {
    let firstCalled!: () => void;
    const called = new Promise<void>((resolve) => { firstCalled = resolve; });
    const fetchImpl = vi.fn(async () => {
      firstCalled();
      return jsonResponse({ detail: 'forbidden' }, 403);
    });
    const transport = new SseTransport('/v1', {
      fetchImpl: fetchImpl as unknown as typeof fetch,
      token: 'header.payload.signature',
      projectId,
      reconnectDelayMs: 1,
    });
    const stop = transport.subscribe('job123456', 0, () => {});
    await called;
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    stop();
  });

  it('keeps transport auth constants aligned with the OpenAPI contract', () => {
    expect(openapi).toContain('Authorization: Bearer <token>');
    expect(openapi).toContain(`name: ${PROJECT_SCOPE_HEADER}`);
    expect(openapi).toContain('exactly one project');
  });

  it('normalises server errors instead of trusting prose fields', async () => {
    const transport = new SseTransport('/v1', {
      fetchImpl: (async () => jsonResponse({ error: { status: 'runner_unconfigured', detail: 'no token' } }, 503)) as unknown as typeof fetch,
    });
    await expect(transport.submit(su2Request)).rejects.toThrow('runner_unconfigured: no token');
  });

  it('rejects a wrong engine and a malformed state', async () => {
    const transport = new SseTransport('/v1', {
      fetchImpl: (async () => jsonResponse({ id: 'x', status: 'exploded' })) as unknown as typeof fetch,
    });
    await expect(transport.submit(browserRequest)).rejects.toThrow('only registered engine jobs');
    await expect(transport.submit({
      schema: JOB_CONTRACT_VERSION, engine: 'Bad Engine', parameters: {},
    })).rejects.toThrow('only registered engine jobs');
    await expect(transport.status('job123456')).rejects.toThrow('malformed job state');
  });

  it('streams known events, drops unknown ones, and resumes from a cursor', () => {
    const sources: FakeEventSource[] = [];
    const received: JobEventV1[] = [];
    const transport = new SseTransport('/v1', {
      eventSource: ((url: string) => {
        const source = new FakeEventSource(url);
        sources.push(source);
        return source as unknown as EventSource;
      }),
    });
    const stop = transport.subscribe('job123456', 3, (record) => received.push(record));
    expect(sources[0].url).toBe('/v1/jobs/job123456/events?last_event_id=3');
    sources[0].emit('running', {}, '4');
    sources[0].emit('future-event', {}, '5');
    sources[0].emit('failed', { error: 'runner disabled' }, '6');
    expect(received.map((e) => e.event)).toEqual(['running', 'failed']);
    expect(received[1].data.error).toBe('runner disabled');
    stop();
    expect(sources[0].closed).toBe(true);
  });

  it('returns a hash-verified artifact or fails closed on a mismatch', async () => {
    const content = 'bundle bytes';
    const expected = Array.from(
      new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(content))),
      (b) => b.toString(16).padStart(2, '0'),
    ).join('');
    const fetchImpl = (async () => new Response(content, { status: 200 })) as unknown as typeof fetch;
    const transport = new SseTransport('/v1', { fetchImpl });
    const good = await transport.artifact('job123456', 'aeroforge-run.zip', expected);
    expect(good.verified).toBe(true);
    expect(good.sha256).toBe(expected);
    const custom = await transport.artifact('job123456', 'model.step', expected);
    expect(custom.verified).toBe(true);
    const bad = await transport.artifact('job123456', 'aeroforge-run.zip', sha);
    expect(bad.verified).toBe(false);
    await expect(transport.artifact('job123456', 'rm -rf /')).rejects.toThrow('artifact name is invalid');
    await expect(transport.artifact('job123456', '../escape')).rejects.toThrow('artifact name is invalid');
  });

  it('reads the artifact descriptor from the replayed event log', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url.endsWith('/jobs/job123456')) return jsonResponse({
        id: 'job123456', status: 'succeeded', engine: 'su2-wedge', request: {}, created: 1, updated: 2, error: null,
      });
      if (url.includes('/events?')) {
        return new Response(
          `id: 1\nevent: queued\ndata: {}\n\nid: 2\nevent: artifacts\ndata: ${JSON.stringify({
            manifest: 'manifest.json',
            artifacts: [
              { name: 'manifest.json', media_type: 'application/json', bytes: 12, sha256: sha },
              { name: 'aeroforge-run.zip', media_type: 'application/zip', bytes: 34, sha256: sha },
            ],
          })}\n\nbad frame without data\n\n`,
          { status: 200 },
        );
      }
      return jsonResponse({}, 404);
    });
    const transport = new SseTransport('/v1', {
      fetchImpl: fetchImpl as unknown as typeof fetch,
      timeoutMs: 100,
      token: 'header.payload.signature',
      projectId,
    });
    const expectedDescriptor = {
      manifest: 'manifest.json',
      artifacts: [
        { name: 'manifest.json', media_type: 'application/json', bytes: 12, sha256: sha },
        { name: 'aeroforge-run.zip', media_type: 'application/zip', bytes: 34, sha256: sha },
      ],
    };
    await expect(transport.result('job123456')).resolves.toEqual(expectedDescriptor);
    expect(calls).toHaveLength(2);
    for (const call of calls) {
      const headers = call.init?.headers as Record<string, string>;
      expect(headers[JOB_AUTH_HEADER]).toBe('Bearer header.payload.signature');
      expect(headers[PROJECT_SCOPE_HEADER]).toBe(projectId);
    }
  });
});

describe('WorkerTransport', () => {
  it('streams typed events and resolves the result through the shared contract', async () => {
    const worker = new FakeWorker();
    const modes: string[] = [];
    const transport = new WorkerTransport(
      () => worker as unknown as Worker,
      async () => ({ ok: true }),
      (mode) => modes.push(mode),
    );
    const receipt = await transport.submit(browserRequest);
    expect(receipt.id).toBe('worker-1');
    expect(worker.posted[0]).toMatchObject({ kind: 'run', id: 1 });

    const received: JobEventV1[] = [];
    const stop = transport.subscribe(receipt.id, 0, (record) => received.push(record));
    worker.emit({ kind: 'event', id: 1, event: { type: 'progress', stage: 'solve', fraction: 0.5 } });
    worker.emit({ kind: 'event', id: 1, event: { type: 'future-event' } });
    worker.emit({ kind: 'result', id: 1, result: { ok: true } });
    expect(received.map((e) => e.event)).toEqual(['queued', 'progress', 'complete']);
    await expect(transport.result(receipt.id)).resolves.toEqual({ ok: true });
    // A terminal job is not sent a late cancellation message.
    await transport.cancel(receipt.id);
    expect(worker.posted).toHaveLength(1);
    stop();
    expect(modes).toEqual(['worker']);
  });

  it('forwards cancellation to an active Worker and resolves cancelled', async () => {
    const worker = new FakeWorker();
    const transport = new WorkerTransport(
      () => worker as unknown as Worker,
      async () => ({ ok: true }),
    );
    const receipt = await transport.submit(browserRequest);
    const received: JobEventV1[] = [];
    transport.subscribe(receipt.id, 0, (record) => received.push(record));
    await transport.cancel(receipt.id);
    expect(worker.posted[1]).toMatchObject({ kind: 'cancel', id: 1 });
    worker.emit({ kind: 'cancelled', id: 1 });
    await expect(transport.result(receipt.id)).resolves.toBeNull();
    expect(received.map((e) => e.event)).toContain('cancelled');
  });

  it('falls back inline when the Worker cannot start', async () => {
    const seen: string[] = [];
    const modes: string[] = [];
    const transport = new WorkerTransport(
      () => { throw new Error('blob worker blocked'); },
      async (_request, onEvent) => {
        onEvent('verdict', { betaDeg: 18 });
        return { inline: true };
      },
      (mode, reason) => { modes.push(`${mode}:${reason ?? ''}`); },
    );
    const receipt = await transport.submit(browserRequest);
    const received: JobEventV1[] = [];
    transport.subscribe(receipt.id, 0, (record) => received.push(record));
    await expect(transport.result(receipt.id)).resolves.toEqual({ inline: true });
    expect(seen).toEqual([]);
    expect(modes[0]).toContain('inline:');
    expect(received.map((e) => e.event)).toContain('verdict');
  });

  it('keeps cancellation semantics when the inline fallback is cancelled', async () => {
    const transport = new WorkerTransport(
      () => { throw new Error('blob worker blocked'); },
      async (_request, _onEvent, shouldCancel) => {
        // Yield once so the caller can cancel after submit() returns but before
        // the fallback resolves its result.
        await Promise.resolve();
        return shouldCancel() ? null : { inline: true };
      },
    );
    const receipt = await transport.submit(browserRequest);
    const received: JobEventV1[] = [];
    transport.subscribe(receipt.id, 0, (record) => received.push(record));
    await transport.cancel(receipt.id);
    await expect(transport.result(receipt.id)).resolves.toBeNull();
    expect(received.map((e) => e.event)).toContain('cancelled');
    expect(received.map((e) => e.event)).not.toContain('complete');
  });

  it('keeps event ids monotonic after the bounded history rolls over', async () => {
    const worker = new FakeWorker();
    const transport = new WorkerTransport(
      () => worker as unknown as Worker,
      async () => ({ ok: true }),
    );
    const receipt = await transport.submit(browserRequest);
    const received: JobEventV1[] = [];
    transport.subscribe(receipt.id, 0, (record) => received.push(record));
    for (let i = 0; i < 205; i += 1) {
      worker.emit({ kind: 'event', id: 1, event: { type: 'log', message: `${i}` } });
    }
    expect(received.at(-1)?.data.message).toBe('204');
    expect(received.at(-1)?.id).toBe(206);
  });

  it('refuses an engine it cannot run and refuses worker artifacts', async () => {
    const transport = new WorkerTransport(
      () => new FakeWorker() as unknown as Worker,
      async () => ({}),
    );
    await expect(transport.submit(su2Request)).rejects.toThrow('only browser-euler');
    await expect(transport.artifact()).rejects.toThrow('no server artifacts');
  });
});
