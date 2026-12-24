import { createHash } from 'node:crypto';
import { expect, test } from '@playwright/test';

type WorkerStats = { created: number; messages: number; errors: string[] };
type CspViolation = { directive: string; blockedURI: string };
type RecordedApiRequest = {
  method: string;
  path: string;
  headers: Record<string, string>;
  body?: string;
};

test('production build serves CSP headers and runs the worker under them', async ({ page }) => {
  test.setTimeout(240_000);

  const cspConsoleErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on('console', (msg) => {
    const text = msg.text();
    if (/Content Security Policy|Refused to/i.test(text)) cspConsoleErrors.push(text);
  });
  page.on('pageerror', (error) => pageErrors.push(error.message));

  // Record CSP violations and worker activity before the app loads. The inline
  // worker starts from a data: URL, so a wrong worker-src or script-src shows
  // up here or in the page console.
  await page.addInitScript(() => {
    const stats: WorkerStats = { created: 0, messages: 0, errors: [] };
    const violations: CspViolation[] = [];
    (window as unknown as { __workerStats: WorkerStats }).__workerStats = stats;
    (window as unknown as { __cspViolations: CspViolation[] }).__cspViolations = violations;
    const record = (event: SecurityPolicyViolationEvent) => {
      const entry = {
        directive: event.effectiveDirective || event.violatedDirective,
        blockedURI: event.blockedURI,
      };
      if (!violations.some((v) => v.directive === entry.directive && v.blockedURI === entry.blockedURI)) {
        violations.push(entry);
      }
    };
    window.addEventListener('securitypolicyviolation', record, true);
    document.addEventListener('securitypolicyviolation', record, true);
    window.Worker = new Proxy(window.Worker, {
      construct(target, args) {
        const worker = Reflect.construct(target, args) as Worker;
        stats.created += 1;
        worker.addEventListener('message', () => { stats.messages += 1; });
        worker.addEventListener('error', (event) => { stats.errors.push(event.message || 'worker error'); });
        return worker;
      },
    });
  });

  const response = await page.goto('/');
  expect(response).not.toBeNull();
  const csp = response!.headers()['content-security-policy'];
  expect(csp).toContain("default-src 'none'");
  expect(csp).toContain("worker-src 'self' blob: data:");
  expect(csp).toContain("'sha256-");

  // The release banner and scope identifier must be present.
  const notice = page.getByRole('note', { name: 'Production scope notice' });
  await expect(notice).toContainText('PRODUCTION SCOPE');
  await expect(page.getByText('cad-studio-v2').first()).toBeVisible();
  await expect(page.getByTestId('panel-provenance')).toContainText('UNAVAILABLE');

  // The release exposes CAD Studio, geometry, export, and wedge verification.
  const nav = page.getByRole('navigation');
  await expect(nav.getByRole('button')).toHaveCount(5);
  await expect(nav.getByRole('button', { name: /Wedge Verification/ })).toBeVisible();
  await expect(nav.getByRole('button', { name: /CAD Studio/ })).toBeVisible();
  await expect(nav.getByRole('button', { name: /Geometry/ })).toBeVisible();
  await expect(nav.getByRole('button', { name: /Export/ })).toBeVisible();
  await expect(nav.getByRole('button', { name: /CAD Agent/ })).toHaveCount(0);

  // CAD Studio works offline: run a deterministic prompt and confirm the
  // sketch document is persisted for geometry and export panels.
  await nav.getByRole('button', { name: /CAD Studio/ }).click();
  await expect(page.getByTestId('cad-studio-panel')).toBeVisible();
  await expect(page.getByTestId('cad-job-panel')).toBeVisible();
  await expect(page.getByTestId('cad-job-service-state')).toContainText('Job service unavailable');
  await expect(page.getByTestId('cad-submit')).toBeDisabled();
  await page.getByTestId('cad-studio-prompt').fill('rectangle 120 x 80 at 10, 20');
  await page.getByTestId('cad-studio-run-prompt').click();
  await expect(page.getByTestId('cad-studio-status')).toContainText('applied 1 operation');
  const savedSketch = await page.evaluate(() => localStorage.getItem('aeroforge.cad.latestSketch.v1'));
  expect(savedSketch ?? '').toContain('"type":"rectangle"');

  // The vendored CADAM/OpenSCAD WASM runs under the production CSP and serves
  // its runtime from the same origin. This guards the vendor staging and the
  // 'wasm-unsafe-eval' CSP entry.
  await expect(page.getByTestId('open-scad-panel')).toBeVisible();
  await page.getByTestId('open-scad-example-cube').click();
  await page.getByTestId('open-scad-run').click();
  await expect(page.getByTestId('open-scad-status')).toContainText('Built 12 triangles', { timeout: 60_000 });
  await expect(page.getByTestId('open-scad-preview').getByTestId('cad-artifact-viewer-canvas')).toBeVisible();
  await expect(page.getByTestId('open-scad-error')).toHaveCount(0);

  await nav.getByRole('button', { name: /Geometry/ }).click();
  await expect(page.getByTestId('geometry-sketch-preview')).toBeVisible();
  await expect(page.getByTestId('geometry-panel')).toContainText('rectangle');

  await nav.getByRole('button', { name: /Export/ }).click();
  await expect(page.getByTestId('export-handoff-panel')).toBeVisible();
  await expect(page.getByTestId('export-sketch-dxf')).toBeEnabled();

  // Wedge Verification still runs the deterministic inline worker.
  await nav.getByRole('button', { name: /Wedge Verification/ }).click();
  await expect(page.getByTestId('panel-provenance')).toContainText('SOLVED');
  await page.getByRole('button', { name: 'Run verification' }).click();

  await expect(page.getByText('Exit criterion met: within 2 percent of exact theory'))
    .toBeVisible({ timeout: 180_000 });
  await expect(page.getByText(/Shock angle beta/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'wedge.step' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'report.md' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'CEP bundle (.zip)' })).toBeVisible();
  await expect(page.getByText(/DEMO MODE/)).toHaveCount(0);
  await expect(page.getByText(/Worker fallback:|Worker could not start/)).toHaveCount(0);

  // The solve must have run in the inline data: worker, not inline fallback.
  const state = await page.evaluate(() => ({
    stats: (window as unknown as { __workerStats: WorkerStats }).__workerStats,
    violations: (window as unknown as { __cspViolations: CspViolation[] }).__cspViolations,
  }));
  expect(state.violations).toEqual([]);
  expect(state.stats.created).toBeGreaterThan(0);
  expect(state.stats.messages).toBeGreaterThan(0);
  expect(state.stats.errors).toEqual([]);
  expect(cspConsoleErrors).toEqual([]);
  expect(pageErrors).toEqual([]);
});

test('production CAD Job panel enables a valid host adapter and sends auth headers', async ({ page }) => {
  test.setTimeout(120_000);
  const projectId = '11111111-1111-4111-8111-111111111111';
  const jobId = 'cad-browser-job-0001';
  const recorded: RecordedApiRequest[] = [];
  const pageErrors: string[] = [];
  page.on('pageerror', (error) => pageErrors.push(error.message));

  const geometryQa = Buffer.from(JSON.stringify({ passed: true, checks: { step_reimport: true, valid: true } }));
  const meshGate = Buffer.from(JSON.stringify({
    passed: true,
    quality: { elements: 128, nodes: 81, min_quality: 0.92, min_angle_deg: 34.5 },
  }));
  const sha256 = (data: Buffer) => createHash('sha256').update(data).digest('hex');
  const artifactDescriptor = {
    manifest: 'manifest.json',
    artifacts: [
      {
        name: 'geometry-qa.json',
        media_type: 'application/json',
        bytes: geometryQa.length,
        sha256: sha256(geometryQa),
      },
      {
        name: 'mesh-gate.json',
        media_type: 'application/json',
        bytes: meshGate.length,
        sha256: sha256(meshGate),
      },
    ],
  };
  const cadRequest = {
    schema: 'aeroforge.cad-request.v1',
    template: 'wedge-2d',
    units: 'm',
    parameters: { theta_deg: 11 },
  };
  const events = [
    { id: 1, event: 'queued', data: {} },
    { id: 2, event: 'running', data: {} },
    { id: 3, event: 'artifacts', data: artifactDescriptor },
    { id: 4, event: 'succeeded', data: {} },
  ];
  const sseBody = events
    .map((event) => `id: ${event.id}\nevent: ${event.event}\ndata: ${JSON.stringify(event.data)}\n\n`)
    .join('');
  const jobState = {
    id: jobId,
    status: 'succeeded',
    engine: 'cad-parametric',
    request: cadRequest,
    created: 1,
    updated: 2,
    error: null,
  };

  await page.route('**/v1/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const headers = await request.allHeaders();
    recorded.push({
      method: request.method(),
      path: url.pathname,
      headers,
      body: request.postData() ?? undefined,
    });
    if (request.method() === 'POST' && url.pathname === '/v1/cad/intent') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          schema: 'aeroforge.cad-intent.v1',
          request: cadRequest,
          evidence: { theta_deg: 'explicit in prompt' },
          defaults: {},
        }),
      });
      return;
    }
    if (request.method() === 'POST' && url.pathname === '/v1/jobs') {
      await route.fulfill({
        status: 202,
        contentType: 'application/json',
        body: JSON.stringify({ id: jobId, status: 'queued', events_url: `/v1/jobs/${jobId}/events` }),
      });
      return;
    }
    if (request.method() === 'GET' && url.pathname === `/v1/jobs/${jobId}`) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(jobState) });
      return;
    }
    if (request.method() === 'GET' && url.pathname === `/v1/jobs/${jobId}/events`) {
      await route.fulfill({ status: 200, contentType: 'text/event-stream', body: sseBody });
      return;
    }
    if (request.method() === 'GET' && url.pathname === `/v1/jobs/${jobId}/artifacts/geometry-qa.json`) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: geometryQa });
      return;
    }
    if (request.method() === 'GET' && url.pathname === `/v1/jobs/${jobId}/artifacts/mesh-gate.json`) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: meshGate });
      return;
    }
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({ detail: `unexpected request: ${request.method()} ${url.pathname}` }),
    });
  });

  await page.addInitScript(({ scope, prefix }) => {
    let count = 0;
    (
      window as unknown as {
        aeroforgeJobService: { projectId: string; getAccessToken: () => Promise<string> };
      }
    ).aeroforgeJobService = {
      projectId: scope,
      getAccessToken: async () => {
        count += 1;
        return `${prefix}${count}`;
      },
    };
  }, { scope: projectId, prefix: 'browser.token.' });

  const response = await page.goto('/');
  expect(response?.status()).toBe(200);

  const nav = page.getByRole('navigation');
  await nav.getByRole('button', { name: /CAD Studio/ }).click();
  await expect(page.getByTestId('cad-job-panel')).toBeVisible();
  await expect(page.getByTestId('cad-job-service-state')).toContainText('signed-in same-origin service');
  await expect(page.getByTestId('cad-job-service-state')).toContainText(projectId.slice(0, 8));
  await expect(page.getByTestId('cad-prompt')).toBeEnabled();
  await expect(page.getByTestId('cad-submit')).toBeEnabled();

  await page.getByTestId('cad-prompt').fill('make a 2D wedge with a 11 degree ramp');
  await page.getByTestId('cad-parse-prompt').click();
  await expect(page.getByTestId('cad-intent-note')).toContainText('Parsed wedge-2d');
  await expect(page.getByTestId('cad-wedge-theta')).toHaveValue('11');

  await page.getByTestId('cad-submit').click();
  await expect(page.getByTestId('cad-status')).toContainText('succeeded', { timeout: 30_000 });
  await expect(page.getByTestId('cad-qa-text')).toContainText('STEP QA passed');
  await expect(page.getByTestId('cad-mesh-text')).toContainText('Mesh gate passed');
  await expect(page.getByTestId('cad-latest-job')).toBeVisible();

  const parseRequest = recorded.find((item) => item.method === 'POST' && item.path === '/v1/cad/intent');
  const submitRequest = recorded.find((item) => item.method === 'POST' && item.path === '/v1/jobs');
  const streamRequest = recorded.find(
    (item) => item.method === 'GET' && item.path === `/v1/jobs/${jobId}/events`,
  );
  const artifactRequests = recorded.filter(
    (item) => item.method === 'GET' && item.path.startsWith(`/v1/jobs/${jobId}/artifacts/`),
  );
  expect(parseRequest).toBeDefined();
  expect(submitRequest).toBeDefined();
  expect(streamRequest).toBeDefined();
  expect(artifactRequests.length).toBeGreaterThanOrEqual(2);

  const authOrder = recorded.filter((item) => item.method !== 'OPTIONS');
  for (const item of authOrder) {
    expect(item.headers.authorization, `${item.method} ${item.path}`).toMatch(/^Bearer browser\.token\.\d+$/);
    expect(item.headers['x-project-id'], `${item.method} ${item.path}`).toBe(projectId);
  }
  expect(parseRequest!.headers.authorization).not.toBe(submitRequest!.headers.authorization);
  expect(streamRequest!.headers.authorization).not.toBe(submitRequest!.headers.authorization);
  expect(submitRequest!.headers['idempotency-key']).toMatch(/^[0-9a-f]{64}$/);
  expect(JSON.parse(parseRequest!.body ?? '{}')).toEqual({ prompt: 'make a 2D wedge with a 11 degree ramp' });
  const submitted = JSON.parse(submitRequest!.body ?? '{}') as {
    engine?: string;
    request?: { template?: string; parameters?: { theta_deg?: number } };
  };
  expect(submitted.engine).toBe('cad-parametric');
  expect(submitted.request?.template).toBe('wedge-2d');
  expect(submitted.request?.parameters?.theta_deg).toBe(11);
  expect(pageErrors).toEqual([]);
});
