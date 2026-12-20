import {expect,test,type Page} from '@playwright/test';
import {fixture,large} from './fixture';

const drafter={path:'/fixtures/models/small draft.gguf',variant:'dflash2',max_tokens:12};
async function setup(page:Page){
  const f=await fixture(page);
  const model={...large,drafters:[drafter]};
  f.models.splice(0,f.models.length,model);
  Object.assign(f.engine,{dflash:true,dflash2:true,draft_sampling:true});
  const preview=()=>f.posts.filter(p=>p.url==='/preview').at(-1)?.data.options;
  return {f,model,preview,toggle:page.getByRole('switch',{name:'DFlash',exact:true}),
    maximum:page.getByLabel('Draft maximum'),sampling:page.getByLabel('Draft sampling'),
    save:page.getByRole('button',{name:'Save',exact:true}),launch:page.getByRole('button',{name:'Launch model'})};
}

test('DFlash uses the compatible draft model, excludes MTP and bounds the shared maximum',async({page})=>{
  const {f,preview,toggle,maximum,sampling,save,launch}=await setup(page);
  const original=f.presets.large[0].options;
  await page.goto('/');
  const mtp=page.getByRole('switch',{name:'MTP'});
  await expect(toggle).toBeEnabled();await expect(toggle).not.toBeChecked();
  await expect(toggle).toHaveAccessibleDescription(/small draft.gguf/);
  await mtp.check();await expect(toggle).toBeDisabled();await mtp.uncheck();
  await toggle.check();await expect(mtp).toBeDisabled();
  await expect(maximum).toHaveValue('7');await expect(sampling).toHaveValue('probabilistic');
  await expect(maximum).toHaveAttribute('max','12');await expect(maximum).toHaveAttribute('min','1');
  await expect.poll(preview).toEqual({...original,dflash:drafter.path,draft_sampling:'probabilistic',draft_max:7});
  for(const bad of ['0','1.5','13','']){
    await maximum.fill(bad);await expect(save).toBeDisabled();await expect(launch).toBeDisabled();
  }
  await maximum.fill('12');await sampling.selectOption('greedy');
  await expect.poll(preview).toEqual({...original,dflash:drafter.path,draft_sampling:'greedy',draft_max:12});
  await maximum.fill('');await toggle.uncheck();
  await expect(maximum).toBeDisabled();await expect(launch).toBeEnabled();await expect(mtp).toBeEnabled();
  await expect.poll(preview).toEqual(original);
});

test('DFlash refresh requires an explicit pick and never substitutes a different file',async({page})=>{
  const {model,preview,toggle,maximum,sampling,save,launch}=await setup(page);
  const first={path:'/fixtures/other/small draft.gguf',variant:'dflash',max_tokens:4};
  model.drafters=[];
  await page.goto('/');
  const refresh=page.getByRole('button',{name:'Refresh drafters'}),picker=page.getByLabel('DFlash drafter');
  await expect(toggle).toBeDisabled();await expect(toggle).toHaveAccessibleDescription(/No compatible drafter/);
  model.drafters=[first,drafter];
  await expect(refresh).toBeVisible();await refresh.click();await toggle.check();
  await expect(picker).toHaveValue('');await expect(launch).toBeDisabled();await expect(save).toBeDisabled();
  await expect(picker.locator('option')).toContainText([first.path,drafter.path]);
  await picker.selectOption(first.path);
  await expect(maximum).toHaveValue('4');await expect(sampling).toHaveValue('');
  await expect(maximum).toHaveAttribute('max','4');
  await expect(sampling.locator('option')).toHaveText(['Engine default','Greedy']);
  await expect.poll(()=>preview()?.dflash).toBe(first.path);expect(preview()).not.toHaveProperty('draft_sampling');
  await picker.selectOption(drafter.path);await expect(sampling).toHaveValue('probabilistic');
  await expect(maximum).toHaveValue('7');await save.click();await expect(save).toBeDisabled();
  model.drafters=[first];await refresh.click();
  await expect(picker.locator('option:checked')).toContainText('Unavailable');await expect(picker).toHaveValue(drafter.path);
  await expect(launch).toBeDisabled();await page.reload();
  await expect(toggle).toBeChecked();await expect(launch).toBeDisabled();
  await page.getByLabel('Context length').fill('12345');await expect(save).toBeDisabled();
  await toggle.uncheck();await expect(launch).toBeEnabled();await expect(save).toBeEnabled();
  await expect.poll(()=>preview()?.context).toBe(12345);expect(preview()).not.toHaveProperty('dflash');
});

test('Glimmer applies only to the draft, preserving the port until an explicit save and launch',async({page})=>{
  const {f,model,preview,toggle,save,launch}=await setup(page);
  const projector='/fixtures/models/mmproj-F16.gguf';
  const options={alias:'glimmer-128k',context:131072,gpu_layers:'all',projector,dflash:drafter.path,
    draft_max:7,draft_sampling:'probabilistic',batch_size:2048,ubatch_size:512,cache_ram:0,image_max_tokens:2048,
    load_mode:'dio',flash_attention:true,fit_off:true,jinja:true,auto_threads:true};
  Object.assign(model,{projectors:[projector],suggestion:{label:'Glimmer 128K',options:{...options,port:8080}}});
  const expected={...f.presets.large[0].options,...options,port:4242};
  await page.goto('/');
  const apply=page.getByRole('button',{name:'Apply Glimmer 128K'});
  await expect(apply).toBeEnabled();await expect(apply).toHaveAccessibleDescription(/24 GB.*vision.*preview/i);
  await expect(toggle).not.toBeChecked();await expect(save).toBeDisabled();
  await page.getByLabel('Reasoning budget (optional)').fill('42');
  await page.getByLabel('Port',{exact:true}).fill('4242');await apply.click();
  await expect(page.getByLabel('Reasoning budget (optional)')).toHaveValue('');
  await expect(toggle).toBeChecked();await expect(page.getByLabel('Vision projector')).toHaveValue(projector);
  await expect.poll(preview).toEqual(expected);
  expect(f.posts.filter(p=>p.url!=='/preview')).toEqual([]);
  await save.click();await expect(save).toBeDisabled();
  expect(f.posts.find(p=>p.url==='/presets/large/std')?.data.options).toEqual(expected);
  await page.reload();await expect(toggle).toBeChecked();await expect(save).toBeDisabled();
  await launch.click();await expect(page.getByRole('button',{name:'Switch model'})).toBeDisabled();
  expect(f.posts.find(p=>p.url==='/launch')?.data.options).toEqual(expected);
  await page.getByLabel('Draft sampling').selectOption('greedy');
  await expect(save).toBeEnabled();await expect(page.getByRole('button',{name:'Switch model'})).toBeEnabled();
  await page.getByLabel('Draft sampling').selectOption('probabilistic');
  await expect(save).toBeDisabled();await expect(page.getByRole('button',{name:'Switch model'})).toBeDisabled();
});

test('Launch tuning validates optional integers and removes overrides on reset',async({page})=>{
  const {f,preview,save,launch}=await setup(page);
  const original=f.presets.large[0].options;
  await page.goto('/');
  const advanced=page.getByRole('region',{name:'Advanced settings'});
  const tuning=advanced.locator('summary',{hasText:'Launch tuning'});
  await expect(tuning).toBeVisible();
  const numbers=['Batch size','Microbatch size','Cache RAM (MiB)','Image max tokens'].map(name=>advanced.getByLabel(name,{exact:true}));
  const [batch,micro,cache,image]=numbers;
  await expect(batch).not.toBeVisible();await tuning.click();
  for(const field of numbers){
    await expect(field).toHaveValue('');
    for(const bad of [field===cache?'-1':'0','1.2','1048577']){
      await field.fill(bad);await expect(launch).toBeDisabled();await expect(save).toBeDisabled();
    }
    await field.fill('1048576');await expect(launch).toBeEnabled();await field.fill('');
  }
  await batch.fill('128');await micro.fill('129');await expect(launch).toBeDisabled();
  await expect(advanced).toContainText(/Microbatch size cannot exceed batch size/i);
  await micro.fill('128');await cache.fill('0');await image.fill('1');
  const mode=advanced.getByLabel('Load mode');await mode.selectOption('mmap');
  const switches=['Flash attention','Disable auto-fit','Jinja templates','Automatic threads'].map(name=>advanced.getByRole('switch',{name}));
  for(const field of switches)await field.check();
  const tuned={...original,batch_size:128,ubatch_size:128,cache_ram:0,image_max_tokens:1,load_mode:'mmap',
    flash_attention:true,fit_off:true,jinja:true,auto_threads:true};
  await expect.poll(preview).toEqual(tuned);await save.click();await expect(save).toBeDisabled();
  await page.reload();await tuning.click();await expect(cache).toHaveValue('0');await expect(mode).toHaveValue('mmap');
  for(const field of numbers)await field.fill('');
  await mode.selectOption('');for(const field of switches)await field.uncheck();
  await expect.poll(preview).toEqual(original);await expect(save).toBeEnabled();
});

test('DFlash controls fit at narrow desktop, wide and mobile sizes with a long drafter name',async({page})=>{
  const {model,toggle,sampling}=await setup(page);
  model.drafters=[{...drafter,path:`/fixtures/models/${'long-draft-model-'.repeat(7)}.gguf`}];
  await page.goto('/');await toggle.check();
  await page.locator('summary',{hasText:'Launch tuning'}).click();
  for(const width of [1180,1920,390]){
    await page.setViewportSize({width,height:900});
    const refresh=page.getByRole('button',{name:'Refresh drafters'});
    const a=(await toggle.boundingBox())!,b=(await refresh.boundingBox())!;
    expect(Math.abs((a.y+a.height/2)-(b.y+b.height/2))).toBeLessThan(3);
    expect(b.x+b.width).toBeLessThan(width);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    expect(await sampling.evaluate(el=>{
      const select=el as HTMLSelectElement,css=getComputedStyle(el);
      const ctx=document.createElement('canvas').getContext('2d')!;
      ctx.font=`${css.fontWeight} ${css.fontSize} ${css.fontFamily}`;
      return select.clientWidth-parseFloat(css.paddingLeft)-parseFloat(css.paddingRight)-ctx.measureText(select.selectedOptions[0].text).width;
    })).toBeGreaterThanOrEqual(0);
  }
});
