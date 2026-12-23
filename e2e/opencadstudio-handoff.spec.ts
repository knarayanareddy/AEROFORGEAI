import { createHash } from 'node:crypto';
import { expect, test } from '@playwright/test';

const projectId = '11111111-1111-4111-8111-111111111111';
const jobId = 'cad-browser-job-0001';

const sha256 = (value: string | Buffer) => createHash('sha256').update(value).digest('hex');

test('embedded OpenCADStudio receives sketch and artifact handoff and draws and edits a line', async ({ page, request }) => {
  test.setTimeout(360_000);

  const version = await request.get('/app/VERSION.json');
  test.skip(
    version.status() === 404,
    'OpenCADStudio web build is not installed. Run npm run fetch:opencadstudio-web, then rerun.',
  );
  expect(version.ok()).toBeTruthy();
  const versionJson = (await version.json()) as { tag?: string };
  expect(versionJson.tag).toBe('v2026.52');

  await page.addInitScript(({ scope }) => {
    (
      window as unknown as {
        aeroforgeJobService: { projectId: string; getAccessToken: () => Promise<string> };
      }
    ).aeroforgeJobService = {
      projectId: scope,
      getAccessToken: async () => 'browser.token.1',
    };
  }, { scope: projectId });

  let artifactDxf = '';
  let artifactHeaders: Record<string, string> = {};
  await page.route('**/v1/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() === 'GET' && url.pathname === `/v1/jobs/${jobId}/artifacts/wedge.dxf`) {
      artifactHeaders = await req.allHeaders();
      await route.fulfill({ status: 200, contentType: 'application/dxf', body: artifactDxf });
      return;
    }
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({ detail: `unexpected request: ${req.method()} ${url.pathname}` }),
    });
  });

  const response = await page.goto('/');
  expect(response?.status()).toBe(200);
  const nav = page.getByRole('navigation');
  await nav.getByRole('button', { name: /CAD Studio/ }).click();
  await expect(page.getByTestId('ocs-web-panel')).toBeVisible();

  // Explicit GPL notice is visible before the workspace is loaded.
  const license = page.getByTestId('ocs-license-notice');
  await expect(license).toBeVisible();
  await expect(license).toContainText('GPL-3.0-or-later');
  await expect(license).toContainText('GNU General Public License v3.0 or later');
  await expect(license).toContainText('commit a9f1cba740f1cf0665d356f4d4ab710a8258600b');
  await expect(license.getByRole('link', { name: '/app/LICENSE' })).toHaveAttribute('href', '/app/LICENSE');
  await expect(license.getByRole('link', { name: 'github.com/HakanSeven12/OpenCADStudio' }))
    .toHaveAttribute('href', 'https://github.com/HakanSeven12/OpenCADStudio/tree/v2026.52');

  // Create a real saved sketch in AeroForge CAD Studio.
  await page.getByTestId('cad-studio-prompt').fill('rectangle 120 x 80 at 10, 20');
  await page.getByTestId('cad-studio-run-prompt').click();
  await expect(page.getByTestId('cad-studio-status')).toContainText('applied 1 operation');
  await expect(page.getByTestId('ocs-handoff-sketch')).toBeEnabled();

  // Use a real AeroForge DXF export as the job drawing artifact.
  artifactDxf = await page.evaluate(() => {
    const api = (
      window as unknown as {
        aeroforgeCadStudio: {
          export: (format: string) => { ok: boolean; result?: { content?: string } };
        };
      }
    ).aeroforgeCadStudio;
    return api.export('dxf').result?.content ?? '';
  });
  expect(artifactDxf).toContain('ENTITIES');

  // Seed the latest CAD job record; the job service route serves wedge.dxf.
  await page.evaluate(({ id, dxf, sha }) => {
    const record = {
      jobId: id,
      completedAt: Date.now(),
      descriptor: {
        manifest: 'manifest.json',
        artifacts: [
          {
            name: 'wedge.dxf',
            media_type: 'application/dxf',
            bytes: new TextEncoder().encode(dxf).byteLength,
            sha256: sha,
          },
          {
            name: 'part.step',
            media_type: 'model/step',
            bytes: 64,
            sha256: 'b'.repeat(64),
          },
        ],
      },
    };
    localStorage.setItem('aeroforge.cad.latestJob.v1', JSON.stringify(record));
    window.dispatchEvent(new Event('aeroforge-cad-job-change'));
  }, { id: jobId, dxf: artifactDxf, sha: sha256(artifactDxf) });

  await expect(page.getByTestId('ocs-handoff-artifact-wedge.dxf')).toBeEnabled();
  await expect(page.getByTestId('ocs-handoff-artifact-unsupported-part.step')).toContainText('drawing-only');

  // Load the real OpenCADStudio v2026.52 WASM workspace.
  await page.getByTestId('ocs-web-load').click();
  const iframe = page.getByTestId('ocs-web-iframe');
  await expect(iframe).toBeVisible();
  await page.waitForFunction(() => {
    const frame = document.querySelector('[data-testid="ocs-web-iframe"]') as HTMLIFrameElement | null;
    const control = frame?.contentWindow
      ? (frame.contentWindow as unknown as { ocsControl?: { request?: unknown } }).ocsControl
      : null;
    return Boolean(control && typeof control.request === 'function');
  }, undefined, { timeout: 180_000 });
  await page.evaluate(async () => {
    const frame = document.querySelector('[data-testid="ocs-web-iframe"]') as HTMLIFrameElement;
    const win = frame.contentWindow as unknown as {
      ocsControl: { ready: Promise<unknown>; request: (payload: unknown) => Promise<Record<string, unknown>> };
    };
    await win.ocsControl.ready;
    const state = await win.ocsControl.request({ op: 'state' });
    if (state && typeof state === 'object' && state.modal) {
      await win.ocsControl.request({ op: 'action', name: 'close_modal' });
    }
  });

  // 1. Handoff the saved AeroForge sketch (DXF) into the embedded workspace.
  await page.getByTestId('ocs-handoff-sketch').click();
  await expect(page.getByTestId('ocs-handoff-status')).toContainText('Opened', { timeout: 60_000 });
  await expect(page.getByTestId('ocs-handoff-status')).toContainText('.dxf');

  const sketchDocument = await page.evaluate(async () => {
    const frame = document.querySelector('[data-testid="ocs-web-iframe"]') as HTMLIFrameElement;
    const control = (frame.contentWindow as unknown as {
      ocsControl: { request: (payload: unknown) => Promise<Record<string, unknown>> };
    }).ocsControl;
    const state = await control.request({ op: 'state' });
    const documents = (state.documents ?? []) as Array<{ id: number; path: string | null }>;
    const current = documents.find((item) => item.id === state.document_id);
    const result = await control.request({
      protocol: 1,
      op: 'query',
      request_id: 'browser-sketch-query',
      document_id: state.document_id,
    });
    const entities = (result.entities ?? []) as Array<{ type?: string }>;
    return {
      documentId: state.document_id,
      path: current?.path ?? null,
      readOnly: state.read_only,
      count: result.count,
      types: entities.map((item) => item.type),
    };
  });
  expect(sketchDocument.readOnly).toBe(false);
  expect(sketchDocument.path ?? '').toMatch(/\.dxf$/);
  expect(sketchDocument.count as number).toBeGreaterThan(0);
  expect(sketchDocument.types).toContain('Polyline');

  // 2. Handoff a manifest-verified CAD job drawing artifact (wedge.dxf).
  await page.getByTestId('ocs-handoff-artifact-wedge.dxf').click();
  await expect(page.getByTestId('ocs-handoff-status')).toContainText('wedge.dxf', { timeout: 60_000 });
  await expect(page.getByTestId('ocs-handoff-status')).toContainText('Opened');
  expect(artifactHeaders.authorization).toMatch(/^Bearer browser\.token\./);
  expect(artifactHeaders['x-project-id']).toBe(projectId);

  const artifactDocument = await page.evaluate(async () => {
    const frame = document.querySelector('[data-testid="ocs-web-iframe"]') as HTMLIFrameElement;
    const control = (frame.contentWindow as unknown as {
      ocsControl: { request: (payload: unknown) => Promise<Record<string, unknown>> };
    }).ocsControl;
    const state = await control.request({ op: 'state' });
    const documents = (state.documents ?? []) as Array<{ id: number; path: string | null }>;
    return {
      documentId: state.document_id,
      path: documents.find((item) => item.id === state.document_id)?.path ?? null,
      readOnly: state.read_only,
    };
  });
  expect(artifactDocument.documentId).not.toBe(sketchDocument.documentId);
  expect(artifactDocument.path ?? '').toMatch(/wedge\.dxf$/);
  expect(artifactDocument.readOnly).toBe(false);

  // 3. Draw and edit a line inside the embedded OpenCADStudio drawing.
  const editResult = await page.evaluate(async ({ documentId }) => {
    const frame = document.querySelector('[data-testid="ocs-web-iframe"]') as HTMLIFrameElement;
    const control = (frame.contentWindow as unknown as {
      ocsControl: { request: (payload: unknown) => Promise<Record<string, unknown>> };
    }).ocsControl;

    const draw = await control.request({
      protocol: 1,
      op: 'run',
      request_id: 'browser-draw-line-1',
      document_id: documentId,
      cmd: 'LINE 500,500 620,540',
    });
    const changes = (draw.changes ?? []) as Array<{ handle?: string; kind?: string }>;
    const added = changes.find((item) => /^added$/i.test(item.kind ?? ''));
    let handle = added?.handle ?? null;

    let before: Array<Record<string, unknown>> = [];
    if (!handle) {
      const query = await control.request({
        protocol: 1,
        op: 'query',
        request_id: 'browser-draw-query',
        document_id: documentId,
      });
      before = (query.entities ?? []) as Array<Record<string, unknown>>;
      const line = before.find((entity) => entity.type === 'Line'
        && Array.isArray(entity.start) && entity.start[0] === 500 && entity.start[1] === 500);
      handle = typeof line?.handle === 'string' ? line.handle : null;
    }
    if (!handle) return { drawOk: draw.ok, handle: null, before: null, move: null, after: null };

    const beforeQuery = await control.request({
      protocol: 1,
      op: 'query',
      request_id: 'browser-before-move',
      document_id: documentId,
    });
    const beforeLine = ((beforeQuery.entities ?? []) as Array<Record<string, unknown>>)
      .find((entity) => entity.handle === handle) ?? null;

    const move = await control.request({
      protocol: 1,
      op: 'entities_transform',
      request_id: 'browser-move-line-1',
      document_id: documentId,
      handles: [handle],
      action: 'move',
      vector: [25, -15, 0],
    });

    const afterQuery = await control.request({
      protocol: 1,
      op: 'query',
      request_id: 'browser-after-move',
      document_id: documentId,
    });
    const afterLine = ((afterQuery.entities ?? []) as Array<Record<string, unknown>>)
      .find((entity) => entity.handle === handle) ?? null;

    return {
      drawOk: draw.ok === true,
      handle,
      before: beforeLine,
      move: { ok: move.ok === true, result: move.result },
      after: afterLine,
    };
  }, { documentId: artifactDocument.documentId });

  expect(editResult.drawOk).toBe(true);
  expect(editResult.handle).toBeTruthy();
  expect(editResult.before).not.toBeNull();
  expect(editResult.before?.type).toBe('Line');
  expect(editResult.before?.start).toEqual([500, 500, 0]);
  expect(editResult.before?.end).toEqual([620, 540, 0]);
  expect(editResult.move?.ok).toBe(true);
  expect(editResult.after).not.toBeNull();
  expect(editResult.after?.start).toEqual([525, 485, 0]);
  expect(editResult.after?.end).toEqual([645, 525, 0]);
});
