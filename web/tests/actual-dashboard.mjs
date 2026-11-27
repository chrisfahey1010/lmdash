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
  const nextPoll = page.waitForResponse(response =>
    response.url() === new URL('/api/status', url).href && response.ok());
  await page.getByRole('button', {name: 'Get started', exact: true}).click();
  await expect(page.getByRole('heading', {name: 'Get started', exact: true})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Connect a running server'})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Run a model on this computer'})).toBeVisible();
  await nextPoll;
  if (process.argv.includes('--local-guide-commands')) {
    await page.getByRole('button', {name: 'Run a model on this computer'}).click();
    // Scope to the command widget, not the enclosing guide or page section.
    const read = title => page.locator('section.command').filter({has: page.getByRole('heading', {name: title, exact: true})})
      .locator('pre').innerText({timeout: 3000});
    const plan = await read('Plan a custom llama.cpp registration');
    const apply = await read('Apply the reviewed plan');
    const commands = {plan, apply};
    if (process.argv.includes('--model-folder-commands')) {
      const section = page.getByRole('region', {name: 'Get started'}).locator('details')
        .filter({has: page.getByText('Set a model folder', {exact: true})});
      await section.locator('summary').press('Enter', {timeout: 3000});
      commands.folder = {plan: await section.locator('pre').nth(0).innerText(),
                         apply: await section.locator('pre').nth(1).innerText()};
    }
    console.log(JSON.stringify(commands));
  }
  assert.deepEqual(errors, []);
  assert.deepEqual(unexpected, []);
  console.log('Chromium opened Get started on the real empty dashboard and polled status; no cross-origin or mutation requests.');
} finally {
  await browser.close();
}
