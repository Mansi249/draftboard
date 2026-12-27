/** Run the shared browser harness serially at high DPI to exercise canvas scaling. */

import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  workers: 1,
  timeout: 60000,
  expect: { timeout: 10000 },
  use: {
    // Network snapshots and action arguments may include test credentials. CI publishes
    // only the filtered action timeline and diagnostics from scripts/playwright_artifacts.py.
    trace: process.env.CI ? { mode: 'retain-on-failure', snapshots: false, screenshots: false,
      sources: false, attachments: false } : 'off',
    screenshot: process.env.CI ? 'only-on-failure' : 'off',
    // Keep the real CORS origin while leaving any user Vite instance on 5173 alone.
    launchOptions: { args: ['--host-resolver-rules=MAP 127.0.0.1:5173 127.0.0.1:15175'] },
    channel: process.env.PW_CHANNEL || 'msedge',
    baseURL: 'http://127.0.0.1:5173',
    deviceScaleFactor: 2,
  },
})
