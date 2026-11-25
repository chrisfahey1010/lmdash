// Invoked by the private-server pytest smoke; this never intercepts local API responses.
import {chromium, expect} from '@playwright/test';
import {existsSync} from 'node:fs';
import assert from 'node:assert/strict';

const url = new URL(process.argv[2]);
assert.equal(url.hostname, '127.0.0.1');
const executablePath = process.env.CHROME_BIN
  ?? (existsSync('/usr/bin/google-chrome') ? '/usr/bin/google-chrome' : undefined);
const browser = await chromium.launch({executablePath});
try {
  const context = await browser.newContext({viewport: {width: 1440, height: 900}});
  const page = await context.newPage();
  const errors = [], unexpected = [];
  page.on('pageerror', error => errors.push(error.message));
  await context.route('**/*', route => {
    const req = route.request();
    if (new URL(req.url()).origin !== url.origin || req.method() !== 'GET') {
      unexpected.push(`${req.method()} ${req.url()}`);
      return route.abort();
    }
    return route.continue();
  });
  await page.goto(url.href);
  await expect(page.getByRole('heading', {name: 'LMDash'})).toBeVisible();
  await expect(page.getByText('Connected', {exact: true})).toBeVisible();
  await expect(page.getByText('Your library is empty', {exact: true})).toBeVisible();
  await expect(page.getByRole('heading', {name: 'Endpoint occupied'})).toBeVisible();
  await expect(page.getByText(/Managed Start\/Stop unavailable/)).toBeVisible();
  await expect(page.getByRole('button', {name: 'Scan folder'})).toBeDisabled();
  await expect(page.getByRole('button', {name: 'Add GGUF'})).toBeEnabled();
  assert.deepEqual(errors, []);
  assert.deepEqual(unexpected, []);
  console.log('Chromium rendered the real empty dashboard with an unverified occupied port; no cross-origin or mutation requests.');
} finally {
  await browser.close();
}
