// Live local-API flow for the structured CAD editors and manifest artifacts.
//
// This spec needs the local integration API and a same-origin proxy (Vite dev
// or preview) with the same AEROFORGE_API_TOKEN. It is opt-in so the standard
// production-profile browser job remains offline and fail-closed:
//
//   export AEROFORGE_API_TOKEN=...
//   export AEROFORGE_ENABLE_RUNNER=true
//   export AEROFORGE_PYTHON=/path/to/runner/venv/bin/python
//   python -m aeroforge_integration.server &
//   AEROFORGE_API_TOKEN="$AEROFORGE_API_TOKEN" npm run preview -- --port 4173 &
//   AEROFORGE_E2E_CAD_JOB=1 npx playwright test --project=cad-job
//
// Set AEROFORGE_E2E_BASE_URL to use an existing dev server instead of the
// demo preview URL.

import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { expect, test, type Page } from '@playwright/test';

const ENABLED = process.env.AEROFORGE_E2E_CAD_JOB === '1';
const REQUIRED_ARTIFACTS = [
  'manifest.json',
  'drawing.svg',
  'drawing.dxf',
  'drawing.pdf',
  'drawing.json',
  'faces.json',
  'geometry-qa.json',
  'mesh-gate.json',
  'cam-plan.json',
];

function sha256Hex(data: Buffer): string {
  return createHash('sha256').update(data).digest('hex');
}

async function waitForJobGates(page: Page): Promise<void> {
  await expect(page.getByTestId('cad-status')).toContainText('status: succeeded', { timeout: 200_000 });
  await expect(page.getByTestId('cad-qa-text')).toContainText('STEP QA passed', { timeout: 60_000 });
  await expect(page.getByTestId('cad-mesh-text')).toContainText('Mesh gate passed', { timeout: 60_000 });
  await expect(page.getByTestId('cad-cam-text')).toContainText('CAM gate passed', { timeout: 60_000 });
  await expect(page.getByTestId('cad-latest-job')).toContainText('latest job saved for Geometry and Export');
}

async function expectArtifactList(page: Page, required: string[]): Promise<void> {
  for (const name of required) {
    await expect(page.getByTestId(`cad-download-${name}`)).toBeVisible();
  }
}

async function downloadAndVerify(page: Page, artifactName: string, kind: 'step' | 'stl'): Promise<Buffer> {
  const [download] = await Promise.all([
    page.waitForEvent('download', { timeout: 30_000 }),
    page.getByTestId(`cad-download-${artifactName}`).click(),
  ]);
  expect(download.suggestedFilename()).toBe(artifactName);
  const path = await download.path();
  expect(path).not.toBeNull();
  const bytes = await readFile(path as string);
  expect(bytes.byteLength).toBeGreaterThan(0);
  if (kind === 'step') {
    expect(bytes.subarray(0, 13).toString('utf8')).toBe('ISO-10303-21;');
  } else {
    const ascii = bytes.subarray(0, 512).toString('utf8').trimStart().toLowerCase().startsWith('solid');
    if (ascii) {
      expect(bytes.toString('utf8')).toContain('facet');
    } else {
      expect(bytes.byteLength).toBeGreaterThanOrEqual(84);
      const count = bytes.readUInt32LE(80);
      expect(count).toBeGreaterThan(0);
      expect(bytes.byteLength).toBe(84 + count * 50);
    }
  }
  const digest = sha256Hex(bytes);
  await expect(page.getByTestId('cad-action-note')).toContainText(artifactName);
  await expect(page.getByTestId('cad-action-note')).toContainText('hash verified');
  await expect(page.getByTestId('cad-action-note')).toContainText(`sha256 ${digest.slice(0, 16)}`);
  return bytes;
}

async function openStudio(page: Page): Promise<void> {
  await page.getByRole('navigation').getByRole('button', { name: /CAD Studio/ }).click();
  await expect(page.getByTestId('cad-job-panel')).toBeVisible({ timeout: 25_000 });
  await expect(page.getByTestId('cad-submit')).toBeEnabled();
}

test.describe('structured CAD editors to real job artifacts', () => {
  test.skip(!ENABLED, 'Set AEROFORGE_E2E_CAD_JOB=1 with the local API and same-origin proxy running.');

  test('general-3d and assembly-3d complete with gates, downloads, and Geometry preview', async ({ page }) => {
    test.setTimeout(300_000);
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    const failedRequests: string[] = [];
    const badResponses: string[] = [];
    page.on('console', (message) => {
      if (message.type() === 'error') consoleErrors.push(message.text());
    });
    page.on('pageerror', (error) => pageErrors.push(error.message));
    page.on('requestfailed', (request) => {
      failedRequests.push(`${request.method()} ${request.url()} :: ${request.failure()?.errorText ?? 'failed'}`);
    });
    page.on('response', (response) => {
      if (response.status() >= 400) {
        badResponses.push(`${response.status()} ${response.request().method()} ${new URL(response.url()).pathname}`);
      }
    });

    await page.goto('/', { waitUntil: 'domcontentloaded' });
    await openStudio(page);
    await expect(page.getByTestId('cad-job-service-state')).toContainText('Job service:');
    await expect(page.getByTestId('cad-job-service-state')).not.toContainText('unavailable');

    // Default general-3d feature tree.
    await page.getByTestId('cad-template').selectOption('general-3d');
    await expect(page.getByTestId('cad-structured-editor')).toBeVisible();
    await expect(page.getByTestId('cad-feature-0')).toBeVisible();
    await page.getByTestId('cad-submit').click();
    await waitForJobGates(page);
    await expectArtifactList(page, [
      ...REQUIRED_ARTIFACTS,
      'model.step',
      'model.stl',
      'model.msh',
      'model.gcode',
    ]);
    const stepBytes = await downloadAndVerify(page, 'model.step', 'step');
    expect(stepBytes.byteLength).toBeGreaterThan(1_000);

    await page.getByRole('navigation').getByRole('button', { name: /Geometry Engine/ }).click();
    await expect(page.getByTestId('geometry-panel')).toBeVisible();
    const generalViewer = page.getByTestId('cad-artifact-viewer').first();
    await expect(generalViewer).toBeVisible({ timeout: 30_000 });
    await expect(generalViewer).toContainText('model.stl');
    await expect(generalViewer).toContainText('triangles');
    await expect(page.getByTestId('geometry-stl-error')).toHaveCount(0);

    // Default assembly-3d feature tree and mating pair. The two boxes touch at
    // x=0, so this also covers coincident assembly faces through meshing and CAM.
    await openStudio(page);
    await page.getByTestId('cad-template').selectOption('assembly-3d');
    await expect(page.getByTestId('cad-structured-editor')).toBeVisible();
    await expect(page.getByTestId('cad-assembly-component-0')).toBeVisible();
    await expect(page.getByTestId('cad-structured-error')).toHaveCount(0);
    await page.getByTestId('cad-submit').click();
    await waitForJobGates(page);
    await expectArtifactList(page, [
      ...REQUIRED_ARTIFACTS,
      'assembly.step',
      'assembly.stl',
      'assembly.msh',
      'assembly.gcode',
    ]);
    const stlBytes = await downloadAndVerify(page, 'assembly.stl', 'stl');
    expect(stlBytes.byteLength).toBeGreaterThan(500);

    await page.getByRole('navigation').getByRole('button', { name: /Geometry Engine/ }).click();
    await expect(page.getByTestId('geometry-panel')).toBeVisible();
    const assemblyViewer = page.getByTestId('cad-artifact-viewer').first();
    await expect(assemblyViewer).toBeVisible({ timeout: 30_000 });
    await expect(assemblyViewer).toContainText('assembly.stl');
    await expect(assemblyViewer).toContainText('triangles');
    await expect(page.getByTestId('geometry-stl-error')).toHaveCount(0);

    expect(failedRequests, failedRequests.join('\n')).toEqual([]);
    expect(badResponses, badResponses.join('\n')).toEqual([]);
    expect(consoleErrors, consoleErrors.join('\n')).toEqual([]);
    expect(pageErrors, pageErrors.join('\n')).toEqual([]);
  });
});
