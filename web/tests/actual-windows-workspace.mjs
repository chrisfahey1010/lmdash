import assert from 'node:assert/strict';
import {chromium, expect} from '@playwright/test';

const [origin, modelPath, inferencePort, action] = process.argv.slice(2);
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.ok(modelPath && Number(inferencePort));
const browser = await chromium.launch({executablePath:process.env.CHROME_BIN});
try {
  const page = await browser.newPage({viewport: {width: 1440, height: 900}});
  await page.goto(origin);
  if (modelPath === '--restore') await restore(page);
  else if (action === '--save') await save(page);
  else await reopenAndLaunch(page, action);
} finally {
  await browser.close();
}

async function save(page) {
  await page.getByRole('button', {name: 'Add GGUF', exact: true}).click();
  const dialog = page.getByRole('dialog', {name: 'Add GGUF'});
  await dialog.getByLabel('GGUF path').fill(modelPath);
  const added = page.waitForResponse(r => r.url() === `${origin}/api/library/add` && r.request().method() === 'POST');
  await dialog.getByRole('button', {name: 'Add to library'}).click();
  assert.equal((await added).status(), 200);
  await expect(dialog).toBeHidden();
  await expect(page.getByRole('combobox', {name: 'Inference engine'})).toHaveValue('llama.cpp');
  await expect(page.getByLabel('GPU layers')).toHaveValue('0');
  await page.getByLabel('Served alias').fill('Workspace source');
  await page.getByRole('spinbutton', {name: 'Context length'}).fill('2048');
  await page.getByRole('spinbutton', {name: 'Port', exact: true}).fill(inferencePort);
  await page.getByLabel('Temperature').fill('0');
  await page.getByLabel('Top K',{exact:true}).fill('21');
  await page.getByLabel('Key cache').selectOption('f16');
  await page.getByLabel('Value cache').selectOption('f16');
  await page.getByLabel('Top P', {exact:true}).fill('0.85');
  const submitting = page.waitForResponse(r => r.url().startsWith(`${origin}/api/presets/`) && r.request().method() === 'POST');
  await page.getByRole('button',{name:'Save As',exact:true}).click();
  await page.getByLabel('Preset name').fill('Workspace CPU overrides');
  await page.getByRole('button',{name:'Save as new preset'}).click();
  const preset=page.getByLabel('Saved preset');
  await expect(preset.locator('option:checked')).toHaveText('Workspace CPU overrides');
  const id=await preset.inputValue();
  const response = await submitting;
  const {preset:saved} = await response.json();
  await page.reload();
  await expect(preset).toHaveValue(id);
  await expect(page.getByLabel('Temperature')).toHaveValue('0');
  assert.equal(saved.id,id);
  assert.deepEqual(saved.options,response.request().postDataJSON().options);
  assert.equal(saved.options.top_k,21);
  assert.equal(saved.options.cache_k,'f16');
  assert.equal(saved.options.cache_v,'f16');
  assert.equal(saved.options.top_p,0.85);
  console.log(JSON.stringify(saved));
}

async function reopenAndLaunch(page,id) {
  // New browser context after dashboard restart: select by ID, not name or row position.
  const preset=page.getByLabel('Saved preset');
  await preset.selectOption(id);
  await expect(preset.locator('option:checked')).toHaveText('Workspace CPU overrides');
  await expect(page.getByLabel('Temperature')).toHaveValue('0');
  const topK=page.getByLabel('Top K',{exact:true});
  await expect(topK).toHaveValue('21');
  await topK.fill('22');
  const saving=page.waitForResponse(r=>r.url().endsWith(`/${id}`)&&r.request().method()==='POST');
  await page.getByRole('button',{name:'Save',exact:true}).click();
  const saved=await saving;
  assert.equal(saved.status(),200);
  await expect(preset).toBeEnabled();
  await expect(page.getByText('Modified',{exact:true})).toHaveCount(0);
  const exact = page.locator('.command').filter({has: page.getByRole('heading', {name: 'Exact launch arguments'})});
  const argvLocator = exact.locator('pre');
  await expect(argvLocator).toContainText(JSON.stringify(modelPath));
  await expect(argvLocator).toContainText(JSON.stringify(inferencePort));
  await expect(exact).toContainText('This is not a terminal command.');
  const argv = JSON.parse(await argvLocator.innerText());
  assert.ok(Array.isArray(argv));
  assert.equal(argv[argv.indexOf('--port') + 1], inferencePort);
  assert.equal(argv[argv.indexOf('--alias') + 1], 'Workspace source');
  assert.equal(Number(argv[argv.indexOf('--temp')+1]),0);
  assert.equal(argv[argv.indexOf('--top-k')+1],'22');
  assert.equal(argv[argv.indexOf('-ctk')+1],'f16');
  assert.equal(argv[argv.indexOf('-ctv')+1],'f16');
  assert.equal(Number(argv[argv.indexOf('--top-p')+1]),0.85);
  const directory=await exact.locator('code').textContent();
  const recheck=page.waitForResponse(r=>r.url()===`${origin}/api/preview`&&r.request().method()==='POST');
  const launching = page.waitForResponse(r => r.url() === `${origin}/api/launch` && r.request().method() === 'POST');
  await page.getByRole('button', {name: 'Launch model', exact: true}).click();
  const response = await launching;
  assert.equal(response.status(), 200, await response.text());
  const posted = response.request().postDataJSON();
  assert.match(posted.review_id, /^[a-f0-9]{64}$/);
  const checked=await (await recheck).json();
  assert.deepEqual(checked.argv,argv);
  assert.equal(checked.working_directory,directory);
  assert.equal(posted.review_id,checked.review_id);
  assert.equal(posted.preset_id,id);
  assert.equal(posted.options.temperature,0);
  assert.equal(posted.options.top_k,22);
  assert.equal(posted.options.gpu_layers, '0');
  assert.equal(posted.expected_run_id, null);
  const started = await response.json();
  assert.equal(started.state, 'loading');
  assert.equal(started.mode, 'cpu');
  assert.deepEqual(started.configuration.options,posted.options);
  assert.deepEqual(posted.options,saved.request().postDataJSON().options);
  assert.equal(started.configuration.preset_id,id);
  console.log(JSON.stringify({argv,working_directory:directory,options:posted.options,run_id:started.run_id}));
}

async function restore(page) {
  const failedRunId=action;
  assert.match(failedRunId, /^[a-f0-9]{32}$/);
  const runtime = page.getByRole('region', {name: 'Active runtime'});
  await expect(runtime.getByText('Failed', {exact: true})).toBeVisible();
  await expect(runtime.getByRole('button', {name: 'Stop model'})).toHaveCount(0);
  await page.getByRole('button', {name: 'Restore previous configuration', exact: true}).click();
  const dialog = page.getByRole('dialog', {name: 'Restore previous configuration?'});
  await expect(dialog.getByText('CPU', {exact: true})).toBeVisible();
  await expect(dialog).toContainText(`127.0.0.1:${inferencePort}`);
  const restoring = page.waitForResponse(r => r.url() === `${origin}/api/restore` && r.request().method() === 'POST');
  await dialog.getByRole('button', {name: 'Confirm restore'}).click();
  const response = await restoring;
  assert.equal(response.status(), 200, await response.text());
  assert.deepEqual(response.request().postDataJSON(), {expected_run_id: failedRunId});
  const result = await response.json();
  assert.equal(result.state, 'loading');
  assert.equal(result.mode, 'cpu');
  assert.equal(result.port, Number(inferencePort));
  assert.notEqual(result.run_id, failedRunId);
  console.log('Production Windows workspace restored the settled failure by its exact token.');
}