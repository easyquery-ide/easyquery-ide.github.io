import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests',
  use: {
    baseURL: 'http://127.0.0.1:5197',
    browserName: 'chromium',
    launchOptions: process.env.EASYQUERY_BROWSER_EXECUTABLE
      ? { executablePath: process.env.EASYQUERY_BROWSER_EXECUTABLE }
      : {},
  },
  webServer: {
    command: 'npm run dev -- --host 127.0.0.1 --port 5197 --strictPort',
    url: 'http://127.0.0.1:5197',
    env: { VITE_ENABLE_WORKSPACE: 'true' },
    reuseExistingServer: false,
  },
})
