// End-to-end demo script (spec: SECURITY, TESTING AND DEMO READINESS §5) against the REAL backend: the desktop launcher
// (backend/app/desktop.py) with file cameras, MediaMTX and the exported UI. Run: VMS_STATIC_EXPORT=1 pnpm build && pnpm e2e
import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  timeout: 240_000,
  expect: { timeout: 30_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list'], ['html', { open: 'never', outputFolder: 'e2e-report' }]],
  globalSetup: './e2e/global-setup.ts',
  use: {
    baseURL: process.env.E2E_BASE_URL,
    viewport: { width: 1600, height: 1000 },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
    ...(process.env.PW_CHANNEL ? { channel: process.env.PW_CHANNEL } : {}),       // e.g. "chrome" locally
    launchOptions: { args: ['--autoplay-policy=no-user-gesture-required'] },
  },
})
