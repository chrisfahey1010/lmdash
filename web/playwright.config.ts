import { defineConfig } from '@playwright/test';
import { existsSync } from 'node:fs';
const executablePath = process.env.CHROME_BIN ?? (existsSync('/usr/bin/google-chrome') ? '/usr/bin/google-chrome' : undefined);
export default defineConfig({
  testDir: './tests', workers: 3, forbidOnly: !!process.env.CI, timeout: 30000,
  use: { baseURL: 'http://127.0.0.1:47362', viewport: {width: 1920, height: 1080}, launchOptions: {executablePath}, screenshot: 'only-on-failure' },
  webServer: { command: 'vite preview --host 127.0.0.1 --port 47362 --strictPort', url: 'http://127.0.0.1:47362', reuseExistingServer: false }
});
