import assert from 'node:assert/strict';
import {chromium, expect} from '@playwright/test';

const [origin, modelPath, inferencePort] = process.argv.slice(2);
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.ok(modelPath && Number(inferencePort));
const browser = await chromium.launch();
try {
  const page = await browser.newPage({viewport: {width: 1440, height: 900}});
  await page.goto(origin);
  await page.getByRole('button', {name: 'Add GGUF', exact: true}).click();
  const dialog = page.getByRole('dialog', {name: 'Add GGUF'});
  await dialog.getByLabel('GGUF path').fill(modelPath);
  const added = page.waitForResponse(r => r.url() === `${origin}/api/library/add` && r.request().method() === 'POST');
  await dialog.getByRole('button', {name: 'Add to library'}).click();
  assert.equal((await added).status(), 200);
  await expect(dialog).toBeHidden();
  await expect(page.getByRole('combobox', {name: 'Inference engine'})).toHaveValue('llama.cpp');
  await expect(page.getByLabel('GPU Layers')).toHaveValue('0');
  await page.getByLabel('Served alias').fill('Workspace source');
  await page.getByRole('spinbutton', {name: 'Context length'}).fill('2048');
  await page.getByRole('spinbutton', {name: 'Port', exact: true}).fill(inferencePort);
  const exact = page.locator('.command').filter({has: page.getByRole('heading', {name: 'Exact launch arguments'})});
  const argvLocator = exact.locator('pre');
  await expect(argvLocator).toContainText(JSON.stringify(modelPath));
  await expect(argvLocator).toContainText(JSON.stringify(inferencePort));
  await expect(exact).toContainText('This is not a terminal command.');
  const argv = JSON.parse(await argvLocator.innerText());
  assert.ok(Array.isArray(argv));
  assert.equal(argv[argv.indexOf('--port') + 1], inferencePort);
  assert.equal(argv[argv.indexOf('--alias') + 1], 'Workspace source');
  const launching = page.waitForResponse(r => r.url() === `${origin}/api/launch` && r.request().method() === 'POST');
  await page.getByRole('button', {name: 'Launch model', exact: true}).click();
  const response = await launching;
  assert.equal(response.status(), 200, await response.text());
  const posted = response.request().postDataJSON();
  assert.match(posted.review_id, /^[a-f0-9]{64}$/);
  assert.equal(posted.options.gpu_layers, '0');
  assert.equal(posted.expected_run_id, null);
  const started = await response.json();
  assert.equal(started.state, 'loading');
  assert.equal(started.mode, 'cpu');
  console.log(`Production Windows workspace started a reviewed CPU Job (${started.run_id}).`);
} finally {
  await browser.close();
}
