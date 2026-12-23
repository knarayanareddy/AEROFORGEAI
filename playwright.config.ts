import { defineConfig, devices } from '@playwright/test';

const demoUrl = 'http://127.0.0.1:4173';
const productionUrl = 'http://127.0.0.1:4174';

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
  ],
});
