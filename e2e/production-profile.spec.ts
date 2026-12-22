import { expect, test } from '@playwright/test';

type WorkerStats = { created: number; messages: number; errors: string[] };
type CspViolation = { directive: string; blockedURI: string };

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
