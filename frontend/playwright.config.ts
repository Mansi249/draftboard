import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  workers: 1,
  timeout: 60000,
  expect: { timeout: 10000 },
  use: {
    channel: process.env.PW_CHANNEL || 'msedge',
    baseURL: 'http://127.0.0.1:5173',
    deviceScaleFactor: 2,
  },
})
