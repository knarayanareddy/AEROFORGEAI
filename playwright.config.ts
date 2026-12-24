import { defineConfig, devices } from '@playwright/test';

const demoUrl = 'http://127.0.0.1:4173';
const productionUrl = 'http://127.0.0.1:4174';
const oidcSignInUrl = 'https://127.0.0.1:4175';
const cadJobUrl = process.env.AEROFORGE_E2E_BASE_URL ?? demoUrl;

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  reporter: 'list',
  use: {
    trace: 'retain-on-failure',
  },
  webServer: [
    {
      command: 'npm run build && npm run preview -- --host 127.0.0.1 --port 4173 --strictPort --bypass-lock',
      url: demoUrl,
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
    {
      command: 'AEROFORGE_OUT_DIR=dist-production npm run build:production && node scripts/serve-static.mjs --dir=dist-production --port=4174',
      url: productionUrl,
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
    {
      // Test-only gateway with a local OIDC provider. Build into an ignored
      // directory so it cannot race the production server above.
      command: 'AEROFORGE_OUT_DIR=build/oidc-e2e-dist npm run build:production && node scripts/serve-production-oidc-e2e.mjs --dir=build/oidc-e2e-dist --port=4175',
      url: `${oidcSignInUrl}/healthz`,
      ignoreHTTPSErrors: true,
      reuseExistingServer: !process.env.CI,
      timeout: 180_000,
    },
  ],
  projects: [
    {
      name: 'demo',
      testMatch: /worker-fallback\.spec\.ts/,
      use: { baseURL: demoUrl, ...devices['Desktop Chrome'] },
    },
    {
      name: 'production',
      testMatch: /(production-profile|opencadstudio-handoff)\.spec\.ts/,
      use: { baseURL: productionUrl, ...devices['Desktop Chrome'] },
    },
    {
      name: 'oidc-signin',
      testMatch: /oidc-signin\.spec\.ts/,
      use: { baseURL: oidcSignInUrl, ignoreHTTPSErrors: true, ...devices['Desktop Chrome'] },
    },
    {
      // Opt-in local API flow; the spec skips unless AEROFORGE_E2E_CAD_JOB=1.
      name: 'cad-job',
      testMatch: /cad-job-structured\.spec\.ts/,
      use: { baseURL: cadJobUrl, ...devices['Desktop Chrome'] },
    },
  ],
});
