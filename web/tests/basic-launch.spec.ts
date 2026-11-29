import {expect,test} from '@playwright/test';
import {fixture,small} from './fixture';

test('CPU starter uses engine defaults until an advanced override is chosen',async({page})=>{
  const f=await fixture(page);
  Object.assign(f.engine,{basic:true,default_port:31677,mtp:false,reasoning_effort:false});
  f.models.splice(0,f.models.length,{...small});
  const options={alias:'small-local',context:2048,gpu_layers:'0',port:31677,mtp:false,draft_max:2,projector:'',
    reasoning:null,cache_k:null,cache_v:null,temperature:null,top_k:null,top_p:null,min_p:null,repeat_penalty:null};
  const initial={id:'cpu',name:'CPU starter',options};
  await page.route('**/api/presets/nine',route=>route.fulfill({json:{presets:[initial]}}));
  await page.goto('/');
  const workspace=page.getByRole('region',{name:'Launch configuration'});
  await expect(workspace.getByLabel('Saved preset').locator('option:checked')).toHaveText('CPU starter');
  await expect(workspace.getByLabel('Context length')).toHaveValue('2048');
  await expect(workspace.getByLabel('Port',{exact:true})).toHaveValue('31677');
  const cache=workspace.getByLabel('Value cache'), mode=workspace.getByLabel('Thinking mode');
  const temperature=workspace.getByLabel('Temperature');
  await expect(cache.locator('option:checked')).toHaveText('Engine default');
  await expect(mode.locator('option:checked')).toHaveText('Engine default');
  await expect(temperature).toHaveValue('');
  await expect(temperature).toHaveAttribute('placeholder','Engine default');
  const posted=()=>f.posts.filter(p=>p.url==='/preview').at(-1)?.data.options;
  await expect.poll(posted).toEqual(options);

  await cache.selectOption('f16');
  await temperature.fill('0');
  await mode.selectOption('off');
  await expect.poll(posted).toEqual({...options,reasoning:'off',cache_v:'f16',temperature:0});
  await cache.selectOption('');
  await temperature.fill('');
  await mode.selectOption('');
  await expect.poll(posted).toEqual(options);
  await expect(workspace.getByRole('button',{name:'Save',exact:true})).toBeDisabled();
  await expect(workspace.getByRole('button',{name:'Launch model',exact:true})).toBeEnabled();
});
