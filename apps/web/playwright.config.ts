import { defineConfig, devices } from '@playwright/test';

/**
 * End-to-end tests run against the real Compose stack: the Next.js console, the
 * FastAPI control plane, an ARQ worker, PostgreSQL, Redis, and the deterministic
 * fake runtime. Nothing here is mocked, which is the point - the critical path
 * has to work through the same machinery a demo uses.
 *
 * Start the stack first (`make up && make seed`), then `pnpm run e2e`.
 */
const WEB_URL = process.env.E2E_WEB_URL ?? 'http://localhost:3000';

export default defineConfig({
  testDir: './tests/e2e',
  timeout: 90_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : [['list']],
  use: {
    baseURL: WEB_URL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
});
