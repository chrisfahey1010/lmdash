import { defineConfig } from '@playwright/test';
import { existsSync } from 'node:fs';
const executablePath = process.env.CHROME_BIN ?? (existsSync('/usr/bin/google-chrome') ? '/usr/bin/google-chrome' : undefined);
const port = Number(process.env.LMDASH_PLAYWRIGHT_PORT ?? 47362);
if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid LMDASH_PLAYWRIGHT_PORT');
const url = `http://127.0.0.1:${port}`;
export default defineConfig({
  testDir: './tests', workers: 3, forbidOnly: !!process.env.CI, timeout: 30000,
  use: { baseURL: url, viewport: {width: 1920, height: 1080}, launchOptions: {executablePath}, screenshot: 'only-on-failure' },
  webServer: { command: `vite preview --host 127.0.0.1 --port ${port} --strictPort`, url, reuseExistingServer: false }
});
