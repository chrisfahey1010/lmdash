import {test,expect} from '@playwright/test';
import {fixture,opts,active,large,small} from './fixture';

test('expires the launch notice after exactly five seconds',async({page})=>{
  await fixture(page);
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.goto('/');
  const launch=page.getByRole('button',{name:'Launch model'});
  await expect(launch).toBeEnabled();
  await page.clock.pauseAt(new Date('2026-01-01T00:00:10Z'));
  await launch.click();
  const notice=page.getByRole('status').filter({hasText:'Launch request submitted.'});
  await expect(notice).toBeVisible();
  await page.clock.runFor(4999);await expect(notice).toBeVisible();
  await page.clock.runFor(1);await expect(notice).toHaveCount(0);
});

test('distinguishes the runtime Stop button with a red background',async({page})=>{
  const f=await fixture(page);f.run={...active};await page.goto('/');
  const stop=page.getByRole('button',{name:'Stop model'});
  await expect(stop).toBeEnabled();
  const [red,green,blue]=await stop.evaluate(el=>getComputedStyle(el).backgroundColor.match(/\d+/g)!.map(Number));
  expect(red).toBeGreaterThan(Math.max(green,blue)*1.5);
});

test('saves changes in place and offers blue Save As even without changes',async({page})=>{
  const f=await fixture(page);await page.goto('/');
  const context=page.getByLabel('Context length');
  const preset=page.getByLabel('Saved preset');
  const save=page.getByRole('button',{name:'Save',exact:true});
  const saveAs=page.getByRole('button',{name:'Save As',exact:true});
  await expect(save).toBeDisabled();await expect(saveAs).toBeEnabled();
  await context.fill('32000');await expect(save).toBeEnabled();
  await context.fill('65000');await expect(save).toBeDisabled();
  await context.fill('32768');await expect(save).toBeEnabled();
  for(const button of [save,saveAs]){
    await expect.poll(()=>button.evaluate(el=>{const [r,g,b]=getComputedStyle(el).backgroundColor.match(/\d+/g)!.map(Number);return b>r+30&&b>g+30;})).toBe(true);
  }
  await save.click();
  await expect(save).toBeDisabled();await expect(page.getByText('Modified',{exact:true})).toHaveCount(0);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(preset).toHaveValue('base');
  expect(f.posts.find(p=>p.url==='/presets/nine/base')?.data).toEqual({options:{...opts,context:32768}});
  await page.reload();await expect(context).toHaveValue('32768');await expect(save).toBeDisabled();
  await saveAs.click();await page.getByLabel('Preset name').fill('Independent copy');
  await page.getByRole('button',{name:'Save as new preset'}).click();
  await expect(preset).toHaveValue('saved');await expect(save).toBeDisabled();
  expect(f.presets.nine.map(p=>[p.id,p.name,p.options.context])).toEqual([['base','Verified 9B baseline',32768],['saved','Independent copy',32768]]);
});

test('offers Save As from an unsaved or invalid draft',async({page})=>{
  const f=await fixture(page);f.presets.nine=[];await page.goto('/');
  await expect(page.getByLabel('Saved preset')).toHaveValue('');
  await expect(page.getByRole('button',{name:'Save',exact:true})).toBeDisabled();
  await page.getByLabel('Context length').fill('');
  await page.getByRole('button',{name:'Save As',exact:true}).click();
  await expect(page.getByRole('dialog').getByText(/positive whole number/)).toBeVisible();
});

test('only offers Switch model for a changed launch draft, including preset identity',async({page})=>{
  const f=await fixture(page);
  f.run={...active,configuration:{model_id:'nine',preset_id:'base',options:{reasoning_budget:null,...opts,context:32768}}};
  f.presets.nine.push({id:'same-values',name:'Separate preset',options:{...opts,context:32768}});
  await page.goto('/');
  const action=page.getByRole('button',{name:'Switch model'});
  const context=page.getByLabel('Context length');
  const preset=page.getByLabel('Saved preset');
  await expect(context).toHaveValue('32768');
  await expect(action).toBeDisabled();
  await context.fill('32000');await expect(action).toBeEnabled();
  await context.fill('32768');await expect(action).toBeDisabled();
  const alias=page.getByLabel('Served alias');
  await alias.fill('another alias');await expect(action).toBeEnabled();
  await alias.fill(opts.alias);await expect(action).toBeDisabled();
  await page.getByRole('button',{name:new RegExp(`^${large.name}`)}).click();await expect(action).toBeEnabled();
  await page.getByRole('button',{name:new RegExp(`^${small.name}`)}).click();await expect(action).toBeDisabled();
  await preset.selectOption('same-values');await expect(action).toBeEnabled();
  await action.click();await page.getByRole('button',{name:'Confirm switch'}).click();
  await expect(page.getByText('Loading',{exact:true})).toBeVisible();
  await expect(action).toBeDisabled();
  expect(f.posts.find(p=>p.url==='/launch')?.data).toEqual({engine:'llama.cpp',model_id:'nine',preset_id:'same-values',options:{...opts,context:32768},expected_run_id:active.run_id});
  await page.reload();await expect(preset).toHaveValue('same-values');await expect(action).toBeDisabled();
});
