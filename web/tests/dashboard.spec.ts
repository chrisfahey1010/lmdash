import {test,expect} from '@playwright/test';
import {fixture,small,large,opts,active} from './fixture';

test('opens the 9B preset without changing the active model; remembers selection',async({page})=>{
  const f=await fixture(page);f.run={...active};await page.goto('/');
  await expect(page.getByRole('heading',{name:small.name})).toBeVisible();
  await expect(page.getByLabel('Context length')).toHaveValue('65000');
  await expect(page.getByText('Existing model',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:new RegExp(large.name)}).click();
  await expect(page.getByRole('heading',{name:large.name})).toBeVisible();
  await expect(page.getByLabel('Context length')).toHaveValue('8192');
  await page.reload();await expect(page.getByRole('heading',{name:large.name})).toBeVisible();
  expect(f.posts).toEqual([]);
});

test('add, scan, filter, edit a preset, copy its command, launch and stop',async({page,context})=>{
  const f=await fixture(page);
  await context.grantPermissions(['clipboard-read','clipboard-write']);await page.goto('/');
  await page.getByRole('button',{name:'Add GGUF'}).click();await page.getByLabel('GGUF path').fill('/fixtures/models/Added GGUF.gguf');
  await page.getByRole('button',{name:'Add to library'}).click();await expect(page.getByRole('button',{name:/Added GGUF.*GiB/})).toBeVisible();
  await page.getByRole('button',{name:'Scan folder'}).click();await page.getByLabel('Search models').fill('qwen3.');await expect(page.getByRole('button',{name:/Added GGUF.*GiB/})).toHaveCount(0);
  await page.getByRole('button',{name:new RegExp(small.name)}).click();await page.getByLabel('Context length').fill('12345');
  await page.getByRole('button',{name:'Advanced settings'}).click();await page.getByLabel('Served alias').fill('Daily model');
  await page.getByRole('button',{name:'Copy command'}).click();expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe("llama-server --alias 'Daily model' -c 12345");await page.keyboard.press('Escape');
  await page.getByRole('button',{name:'Save preset'}).click();await page.getByLabel('Preset name').fill('Daily work');await page.getByRole('button',{name:'Save as new preset'}).click();
  await expect(page.getByLabel('Saved preset')).toHaveValue('saved');
  await page.getByRole('button',{name:'Launch model'}).click();await expect(page.getByText('Loading',{exact:true})).toBeVisible();
  f.run.state='ready';f.lines=['Listening on loopback','Runtime initialized'];await expect(page.getByText('Runtime initialized',{exact:true})).toBeVisible();await expect(page.getByText('Ready',{exact:true})).toBeVisible();
  await page.reload();await expect(page.getByText('Daily model',{exact:true})).toBeVisible();await page.getByRole('button',{name:'Stop model'}).click();await page.getByRole('dialog').getByRole('button',{name:'Confirm stop'}).click();await expect(page.getByText('Idle',{exact:true})).toBeVisible();
  expect(f.posts.filter(p=>p.url==='/launch').map(p=>p.data)).toEqual([{model_id:'nine',options:{...opts,alias:'Daily model',context:12345},expected_run_id:null}]);
  expect(f.posts.find(p=>p.url==='/stop')?.data).toEqual({expected_run_id:'fresh'});expect(f.posts.some(p=>p.url==='/library/scan')).toBeTruthy();
  expect(f.posts.every(p=>p.marker==='1'&&p.content==='application/json')).toBeTruthy();
});

test('requires actual run identity and refuses a stale switch confirmation',async({page})=>{
  const f=await fixture(page);f.run={...active};await page.goto('/');await page.getByRole('button',{name:'Switch model'}).click();
  const dialog=page.getByRole('dialog');await expect(dialog.getByText('Existing model',{exact:true})).toBeVisible();await expect(dialog.getByText(small.name,{exact:true})).toBeVisible();
  f.run.run_id='other';f.run.name='Another run';await dialog.getByRole('button',{name:'Confirm switch'}).click();await expect(page.getByText(/run changed/i)).toBeVisible();expect(f.posts.filter(p=>p.url==='/launch')).toHaveLength(0);
  await page.getByRole('button',{name:'Switch model'}).click();await dialog.getByRole('button',{name:'Confirm switch'}).click();await expect(page.getByText('Loading',{exact:true})).toBeVisible();expect(f.posts.filter(p=>p.url==='/launch').at(-1)?.data.expected_run_id).toBe('other');
});

test('conflicts and stale status fail closed; launch errors remain actionable',async({page})=>{
  const f=await fixture(page);f.run={...active,state:'conflict',managed:false,run_id:null,detail:'Port belongs to another application.'};await page.goto('/');
  await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();await expect(page.getByText(/Port belongs to another application/).first()).toBeVisible();await expect(page.getByRole('button',{name:'Stop model'})).toHaveCount(0);
  f.run.state='external';await expect(page.getByText('External',{exact:true})).toBeVisible();await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();
  f.run.state='idle';f.statusFail=true;await expect(page.getByText(/Status probe timed out/).first()).toBeVisible({timeout:8000});await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();
  f.statusFail=false;f.fail='GPU allocation failed.';await expect(page.getByRole('button',{name:'Launch model'})).toBeEnabled({timeout:8000});await page.getByRole('button',{name:'Launch model'}).click();await expect(page.getByRole('alert').filter({hasText:'GPU allocation failed.'})).toBeVisible();expect(f.posts.filter(p=>p.url==='/stop')).toEqual([]);
});

test('shows only advertised speech actions, rechecks them, and bounds the journal',async({page})=>{
  const f=await fixture(page);f.run={...active};f.lines=Array.from({length:600},(_,i)=>`Journal entry ${i}`);await page.goto('/');await expect(page.getByText('Ready on demand',{exact:true})).toBeVisible();await expect(page.getByText('Journal entry 599',{exact:true})).toBeVisible();await expect(page.getByText('Journal entry 0',{exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Start Kokoro'})).toHaveCount(0);await page.getByRole('button',{name:'Start Parakeet'}).click();await page.getByRole('button',{name:'Cancel',exact:true}).click();expect(f.posts).toHaveLength(0);
  await page.getByRole('button',{name:'Start Parakeet'}).click();await page.getByRole('dialog').getByRole('button',{name:'Confirm start'}).click();await expect(page.getByRole('button',{name:'Stop Parakeet'})).toBeVisible();expect(f.posts.map(p=>p.url)).toEqual(['/services/parakeet/start']);
});

test('offers explicit recovery after replacement failure and rejects stale confirmation',async({page})=>{
  const f=await fixture(page);f.run={...active};await page.goto('/');
  const offer=page.getByRole('button',{name:'Restore previous configuration'});
  await expect(offer).toHaveCount(0);
  await page.getByRole('button',{name:'Switch model'}).click();
  await page.getByRole('button',{name:'Confirm switch'}).click();
  await expect(page.getByText('Loading',{exact:true})).toBeVisible();
  f.run={...f.run,state:'failed',detail:'Allocation failed.',previous:{name:active.name,port:active.port}};
  await expect(offer).toBeEnabled();
  expect(f.posts.filter(p=>p.url==='/restore')).toHaveLength(0);

  await offer.focus();await page.keyboard.press('Enter');
  const dialog=page.getByRole('dialog',{name:'Restore previous configuration?'});
  await expect(dialog.getByText(active.name,{exact:true})).toBeVisible();
  await expect(dialog.getByText(opts.alias,{exact:true})).toBeVisible();
  await expect(dialog.getByText('127.0.0.1:8222',{exact:true})).toBeVisible();
  await page.keyboard.press('Escape');await expect(offer).toBeFocused();
  expect(f.posts.filter(p=>p.url==='/restore')).toHaveLength(0);

  await offer.click();f.run.run_id='another-failure';
  await dialog.getByRole('button',{name:'Confirm restore'}).click();
  await expect(page.getByRole('alert').filter({hasText:/run changed/i})).toBeVisible();
  expect(f.posts.filter(p=>p.url==='/restore')).toHaveLength(0);

  await offer.click();await dialog.getByRole('button',{name:'Confirm restore'}).click();
  const runtime=page.getByRole('region',{name:'Active runtime'});
  await expect(runtime.getByRole('heading',{name:active.name})).toBeVisible();
  await expect(runtime.getByText('Loading',{exact:true})).toBeVisible();
  await expect(offer).toHaveCount(0);
  expect(f.posts.filter(p=>p.url==='/restore')).toEqual([{url:'/restore',data:{expected_run_id:'another-failure'},marker:'1',content:'application/json'}]);
});
