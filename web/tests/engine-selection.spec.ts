import {test,expect} from '@playwright/test';
import {fixture,small} from './fixture';

const available={available:true,version:'test'};

test('keeps an unverified engine selectable without discarding the original model or draft',async({page})=>{
  const f=await fixture(page);
  await page.goto('/');
  const workspace=page.getByRole('region',{name:'Launch configuration'});
  const engine=workspace.getByLabel('Inference engine');
  const context=workspace.getByLabel('Context length');
  await expect(engine).toHaveValue('llama.cpp');
  expect(await workspace.getByLabel('Saved preset').evaluate((preset)=>Boolean(preset.compareDocumentPosition(document.querySelector('[aria-label="Inference engine"]')!) & Node.DOCUMENT_POSITION_FOLLOWING))).toBe(true);
  await context.fill('12345');
  await engine.selectOption('strata');
  await expect(workspace.getByRole('heading',{name:small.name})).toBeVisible();
  await expect(workspace.getByText(/prepared Strata profile/)).toBeVisible();
  await expect(workspace.getByRole('button',{name:'Launch model'})).toBeDisabled();
  await engine.selectOption('maya');
  await expect(workspace.getByText(/prepared Maya installation/)).toBeVisible();
  await engine.selectOption('llama.cpp');
  await expect(context).toHaveValue('12345');
  expect(f.posts.filter(p=>p.url!=='/preview')).toEqual([]);
});

test('shows known build-specific incompatibility without disallowing another unverified engine',async({page})=>{
  const f=await fixture(page);
  const maya={id:'maya:inkling-2-mini',engine:'maya',name:'Inkling 2 Mini',available:false,profiles:{},revision:null};
  await page.route('**/api/library',r=>r.fulfill({json:{root:'/models',engine:f.engine,engines:{maya:available,strata:available},
    models:[maya], model_entries:[{id:'inkling',name:maya.name,targets:{maya:[maya.id]},incompatible:{'llama.cpp':'This build does not recognize inkling2.'}}]}}));
  await page.goto('/');
  const engine=page.getByLabel('Inference engine');
  await expect(engine).toHaveValue('maya');
  await expect(engine.locator('option[value="llama.cpp"]')).toBeDisabled();
  await expect(page.getByText(/does not recognize inkling2/)).toBeVisible();
  await engine.selectOption('strata');
  await expect(engine).toHaveValue('strata');
});

test('checks an exact GGUF with Strata without launching when no prepared profile exists',async({page})=>{
  const f=await fixture(page);
  const entry={id:'exact-model',name:small.name,targets:{'llama.cpp':[small.id]},gguf_path:small.path};
  await page.route('**/api/library',r=>r.fulfill({json:{root:'/models',engine:f.engine,engines:{strata:available},models:[small],model_entries:[entry]}}));
  let checked=false;
  await page.route('**/api/library/exact-model/strata-check',r=>{
    expect(r.request().method()).toBe('POST');
    expect(r.request().postDataJSON()).toEqual({});
    checked=true;return r.fulfill({json:{status:'unsupported',detail:'This Strata build does not support these weights.'}});
  });
  await page.goto('/');
  await page.getByLabel('Inference engine').selectOption('strata');
  await page.getByRole('button',{name:'Check with Strata'}).click({timeout:3000});
  await expect(page.getByText('This Strata build does not support these weights.')).toBeVisible();
  expect(checked).toBe(true);
  expect(f.posts.filter(p=>p.url==='/launch'||p.url==='/stop')).toEqual([]);
});

test('indexes the same native GGUF for a llama.cpp trial without changing the model selection',async({page})=>{
  const f=await fixture(page);
  const path='/fixtures/models/native-weights.gguf';
  const maya={id:'maya:prepared',engine:'maya',name:'Test checkpoint',available:false,profiles:{},revision:null};
  await page.route('**/api/library',r=>{
    const added=f.models.find(m=>m.path===path);
    return r.fulfill({json:{root:'/models',engine:f.engine,engines:{maya:available},models:[maya,...(added?[added]:[])],
      model_entries:[{id:'checkpoint',name:maya.name,gguf_path:path,targets:{maya:[maya.id],...(added?{'llama.cpp':[added.id]}:{})}}]}});
  });
  await page.goto('/');
  const engine=page.getByLabel('Inference engine');
  await engine.selectOption('llama.cpp');
  await page.getByRole('button',{name:'Use this GGUF with llama.cpp'}).click();
  await expect(page.getByLabel('Context length')).toBeVisible();
  await expect(page.getByRole('region',{name:'Model library'}).getByRole('button',{name:/^Test checkpoint/})).toHaveAttribute('aria-pressed','true');
  await expect(page.getByRole('region',{name:'Launch configuration'}).getByRole('heading',{name:'Test checkpoint',exact:true})).toBeVisible();
  await expect(engine).toHaveValue('llama.cpp');
  expect(f.posts.filter(p=>p.url==='/library/add').map(p=>p.data)).toEqual([{path}]);
  expect(f.posts.filter(p=>p.url==='/launch')).toEqual([]);
  await page.getByRole('button',{name:'Launch model'}).click();
  await expect.poll(()=>f.posts.find(p=>p.url==='/launch')?.data).toMatchObject({engine:'llama.cpp',model_id:'added'});
});
