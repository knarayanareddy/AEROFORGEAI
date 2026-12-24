import { expect, test, type BrowserContext, type Page } from '@playwright/test';

const projectId = '11111111-1111-4111-8111-111111111111';
const scenarioCookie = 'aeroforge-e2e-scenario';

type ApiRequest = { method: string; path: string; headers: Record<string, string> };

function trackOidc(page: Page) {
  const authRequests: string[] = [];
  const tokenRequests: string[] = [];
  const tokenStatuses: number[] = [];
  const cspErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname === '/oidc/auth') authRequests.push(request.method());
    if (url.pathname === '/oidc/token') tokenRequests.push(request.method());
  });
  page.on('response', (response) => {
    const url = new URL(response.url());
    if (url.pathname === '/oidc/token') tokenStatuses.push(response.status());
  });
  page.on('console', (message) => {
    if (/Content Security Policy|Refused to/i.test(message.text())) cspErrors.push(message.text());
  });
  page.on('pageerror', (error) => pageErrors.push(error.message));
  return { authRequests, tokenRequests, tokenStatuses, cspErrors, pageErrors };
}

async function setScenario(context: BrowserContext, baseURL: string, scenario: string) {
  await context.addCookies([
    { name: scenarioCookie, value: scenario, url: `${baseURL}/` },
  ]);
}

async function waitForCallbackNavigation(page: Page, trigger: () => Promise<unknown>) {
  const callbackResponse = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname === '/'
      && (url.searchParams.has('code') || url.searchParams.has('error'));
  }, { timeout: 60_000 });
  const navigation = trigger().catch((error: unknown) => {
    // The app redirects immediately after loading its config; the initial
    // navigation can be aborted by the same-origin authorization redirect.
    if (!String(error).includes('ERR_ABORTED')) throw error;
  });
  const response = await callbackResponse;
  await navigation;
  expect(response.status()).toBe(200);
}

test('built-in OIDC sign-in completes PKCE, keeps the token in memory, and enables the job panel', async ({
  page,
}) => {
  test.setTimeout(180_000);
  const oidc = trackOidc(page);
  const apiRequests: ApiRequest[] = [];
  const apiRequestMethods: string[] = [];

  page.on('request', (request) => {
    const url = new URL(request.url());
    if (!url.pathname.startsWith('/v1/')) return;
    apiRequestMethods.push(request.method());
  });

  await page.route('**/v1/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const headers = await request.allHeaders();
    apiRequests.push({ method: request.method(), path: url.pathname, headers });
    if (request.method() === 'POST' && url.pathname === '/v1/cad/intent') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          schema: 'aeroforge.cad-intent.v1',
          request: {
            schema: 'aeroforge.cad-request.v1',
            template: 'wedge-2d',
            units: 'm',
            parameters: { theta_deg: 11 },
          },
          evidence: { theta_deg: 'explicit in prompt' },
          defaults: {},
        }),
      });
      return;
    }
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({ detail: `unexpected request: ${request.method()} ${url.pathname}` }),
    });
  });

  const tokenResponsePromise = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname === '/oidc/token' && response.request().method() === 'POST';
  }, { timeout: 60_000 });

  await waitForCallbackNavigation(page, () => page.goto('/', { waitUntil: 'commit' }));
  const tokenResponse = await tokenResponsePromise;
  expect(tokenResponse.status()).toBe(200);
  await expect.poll(() => oidc.tokenRequests.length).toBe(1);
  expect(oidc.authRequests).toHaveLength(1);

  const nav = page.getByRole('navigation');
  await expect(nav.getByRole('button', { name: /CAD Studio/ })).toBeVisible({ timeout: 60_000 });
  await nav.getByRole('button', { name: /CAD Studio/ }).click();
  await expect(page.getByTestId('cad-job-service-state')).toContainText('signed-in same-origin service');
  await expect(page.getByTestId('cad-job-service-state')).toContainText(projectId.slice(0, 8));
  await expect(page.getByTestId('cad-submit')).toBeEnabled();

  const finalUrl = new URL(page.url());
  expect(finalUrl.pathname).toBe('/');
  expect(finalUrl.search).toBe('');
  expect(finalUrl.searchParams.has('code')).toBe(false);
  expect(finalUrl.searchParams.has('state')).toBe(false);

  const configMeta = await page.evaluate(async () => {
    const response = await fetch('/job-service-config.json', { cache: 'no-store' });
    return {
      status: response.status,
      cacheControl: response.headers.get('cache-control'),
      contentType: response.headers.get('content-type'),
      body: await response.json() as Record<string, unknown>,
    };
  });
  expect(configMeta.status).toBe(200);
  expect(configMeta.cacheControl).toBe('no-store');
  expect(configMeta.contentType).toContain('application/json');
  expect(configMeta.body.schemaVersion).toBe('aeroforge.job-service.v1');
  expect(configMeta.body.clientSecret).toBeUndefined();

  const storage = await page.evaluate(() => ({
    localStorage: Object.fromEntries(Object.entries(localStorage)),
    sessionStorage: Object.fromEntries(Object.entries(sessionStorage)),
  }));
  const storageText = JSON.stringify(storage);
  expect(storageText).not.toMatch(/e2e-access-token-/);
  expect(storageText).not.toContain('access_token');
  expect(storage.sessionStorage['aeroforge.job-service.oidc.v1']).toBeUndefined();

  // The in-memory adapter must send the issued bearer token and project scope
  // on same-origin API requests, with no CORS preflight.
  await page.getByTestId('cad-prompt').fill('make a 2D wedge with a 11 degree ramp');
  await page.getByTestId('cad-parse-prompt').click();
  await expect(page.getByTestId('cad-intent-note')).toContainText('Parsed wedge-2d');

  expect(apiRequests).toHaveLength(1);
  const [parseRequest] = apiRequests;
  expect(parseRequest.method).toBe('POST');
  expect(parseRequest.path).toBe('/v1/cad/intent');
  expect(parseRequest.headers.authorization).toMatch(/^Bearer e2e-access-token-[A-Za-z0-9_-]+$/);
  expect(parseRequest.headers['x-project-id']).toBe(projectId);
  expect(apiRequestMethods.filter((method) => method === 'OPTIONS')).toEqual([]);
  expect(oidc.authRequests).toHaveLength(1);
  expect(oidc.tokenRequests).toHaveLength(1);
  expect(oidc.cspErrors).toEqual([]);
  expect(oidc.pageErrors).toEqual([]);
});

test('a mismatched callback state fails closed without token exchange or redirect loop', async ({
  page,
  context,
  baseURL,
}) => {
  test.setTimeout(120_000);
  const origin = baseURL ?? 'https://127.0.0.1:4175';
  await setScenario(context, origin, 'bad-state');
  const oidc = trackOidc(page);

  await waitForCallbackNavigation(page, () => page.goto('/', { waitUntil: 'commit' }));
  await expect.poll(() => oidc.authRequests.length).toBe(1);
  await page.waitForTimeout(500);
  expect(oidc.tokenRequests).toEqual([]);

  const finalUrl = new URL(page.url());
  expect(finalUrl.pathname).toBe('/');
  expect(finalUrl.search).toBe('');

  const nav = page.getByRole('navigation');
  await expect(nav.getByRole('button', { name: /CAD Studio/ })).toBeVisible({ timeout: 60_000 });
  await nav.getByRole('button', { name: /CAD Studio/ }).click();
  const state = page.getByTestId('cad-job-service-state');
  await expect(state).toContainText('Job service unavailable');
  await expect(state).toContainText('state did not match');
  await expect(page.getByTestId('cad-submit')).toBeDisabled();

  await page.waitForTimeout(500);
  expect(oidc.authRequests).toHaveLength(1);
  expect(new URL(page.url()).search).toBe('');
  const pending = await page.evaluate(() => sessionStorage.getItem('aeroforge.job-service.oidc.v1'));
  expect(pending).toBeNull();
  const storageText = await page.evaluate(() => JSON.stringify({
    local: Object.fromEntries(Object.entries(localStorage)),
    session: Object.fromEntries(Object.entries(sessionStorage)),
  }));
  expect(storageText).not.toMatch(/e2e-access-token-/);
  expect(oidc.cspErrors).toEqual([]);
  expect(oidc.pageErrors).toEqual([]);
});

test('a failed token exchange fails closed without a redirect loop and cleans the callback query', async ({
  page,
  context,
  baseURL,
}) => {
  test.setTimeout(120_000);
  const origin = baseURL ?? 'https://127.0.0.1:4175';
  await setScenario(context, origin, 'token-error');
  const oidc = trackOidc(page);

  const tokenResponsePromise = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname === '/oidc/token' && response.request().method() === 'POST';
  }, { timeout: 60_000 });

  await waitForCallbackNavigation(page, () => page.goto('/', { waitUntil: 'commit' }));
  const tokenResponse = await tokenResponsePromise;
  expect(tokenResponse.status()).toBe(400);
  await expect.poll(() => oidc.tokenRequests.length).toBe(1);
  expect(oidc.authRequests).toHaveLength(1);

  const finalUrl = new URL(page.url());
  expect(finalUrl.pathname).toBe('/');
  expect(finalUrl.search).toBe('');

  const nav = page.getByRole('navigation');
  await expect(nav.getByRole('button', { name: /CAD Studio/ })).toBeVisible({ timeout: 60_000 });
  await nav.getByRole('button', { name: /CAD Studio/ }).click();
  const state = page.getByTestId('cad-job-service-state');
  await expect(state).toContainText('Job service unavailable');
  await expect(state).toContainText('sign-in failed');
  await expect(state).toContainText('invalid_grant');
  await expect(page.getByTestId('cad-submit')).toBeDisabled();

  await page.waitForTimeout(500);
  expect(oidc.authRequests).toHaveLength(1);
  expect(oidc.tokenRequests).toHaveLength(1);
  expect(new URL(page.url()).search).toBe('');
  const pending = await page.evaluate(() => sessionStorage.getItem('aeroforge.job-service.oidc.v1'));
  expect(pending).toBeNull();
  expect(oidc.cspErrors).toEqual([]);
  expect(oidc.pageErrors).toEqual([]);
});
