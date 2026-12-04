import {expect,test} from '@playwright/test';
import {fixture,large,small} from './fixture';

test('reveals the trash on hover and removes only the confirmed model',async({page})=>{
  const f=await fixture(page);
  let requests=0;
  await page.route('**/api/library/remove',async route=>{
    const request=route.request();
    expect(request.method()).toBe('POST');
    expect(request.headers()['x-lmdash-request']).toBe('1');
    expect(request.postDataJSON()).toEqual({model_ids:[small.id]});
    requests++;
    f.models=f.models.filter(m=>m.id!==small.id);
    await route.fulfill({json:{removed:[small.id]}});
  });
  await page.goto('/');
  const library=page.getByRole('region',{name:'Model library'});
  const selected=library.getByRole('button',{name:new RegExp(`^${small.name}`)});
  const other=library.getByRole('button',{name:new RegExp(`^${large.name}`)});
  const trash=library.getByRole('button',{name:`Remove from library: ${small.name}`});
  const otherTrash=library.getByRole('button',{name:`Remove from library: ${large.name}`});
  await expect(selected).toHaveAttribute('aria-pressed','true');
  await expect(trash).toHaveCSS('opacity','0');
  await selected.hover();
  await expect(trash).toHaveCSS('opacity','1');
  await expect(otherTrash).toHaveCSS('opacity','0');
  await page.getByRole('heading',{name:'Model library'}).hover();
  await expect(trash).toHaveCSS('opacity','0');
  await selected.hover();
  await trash.click();
  const dialog=page.getByRole('dialog',{name:'Remove from library?'});
  await expect(dialog).toContainText(small.name);
  await expect(dialog).toContainText('will not be deleted');
  await expect(dialog.getByRole('button',{name:'Cancel'})).toBeFocused();
  await dialog.getByRole('button',{name:'Cancel'}).click();
  expect(requests).toBe(0);
  await expect(selected).toHaveAttribute('aria-pressed','true');
  await selected.hover();
  await trash.click();
  await dialog.getByRole('button',{name:'Remove from library'}).click();
  await expect(dialog).toBeHidden();
  await expect(selected).toHaveCount(0);
  expect(requests).toBe(1);
  await expect(other).toHaveAttribute('aria-pressed','true');
  await expect(library.getByRole('status')).toContainText('Removed from library');
  await expect(library.getByRole('searchbox')).toBeFocused();
  await page.reload();
  await expect(other).toBeVisible();
  await expect(selected).toHaveCount(0);
});

test('keeps focus on a failed removal and keeps other engines on a shared card',async({page})=>{
  const f=await fixture(page);
  const shared='shared-checkpoint',alias={...small,id:'alias',path:'/fixtures/models/alias.gguf'};
  const strata={id:'strata:local',engine:'strata',name:'Local profile',profile:'local',revision:'r1',available:true};
  let requests=0;
  await page.route('**/api/library',route=>route.fulfill({json:{
    root:'/fixtures/models',engine:f.engine,engines:{strata:f.engine},
    models:requests<2?[small,alias,strata]:[strata],
    model_entries:[{id:shared,name:'Shared checkpoint',targets:{strata:[strata.id],...(requests<2?{'llama.cpp':[small.id,alias.id]}:{})}}],
  }}));
  await page.route('**/api/library/remove',async route=>{
    expect(route.request().postDataJSON()).toEqual({model_ids:[small.id,alias.id]});
    if(++requests===1)return route.fulfill({status:503,json:{detail:'Library is temporarily unavailable.'}});
    await route.fulfill({json:{removed:[small.id,alias.id]}});
  });
  await page.goto('/');
  const library=page.getByRole('region',{name:'Model library'});
  const row=library.getByRole('button',{name:/^Shared checkpoint/});
  const trash=library.getByRole('button',{name:'Remove GGUF from library: Shared checkpoint'});
  const engine=page.getByLabel('Inference engine');
  await expect(engine).toHaveValue('llama.cpp');
  await engine.selectOption('strata');
  await engine.selectOption('llama.cpp');
  await row.focus();
  await page.keyboard.press('Tab');
  await expect(trash).toBeFocused();
  await expect(trash).toHaveCSS('opacity','1');
  await page.keyboard.press('Enter');
  const dialog=page.getByRole('dialog',{name:'Remove GGUF from library?'});
  await expect(dialog).toContainText('Other engine profiles will stay');
  await page.keyboard.press('Escape');
  await expect(trash).toBeFocused();
  expect(requests).toBe(0);
  await page.keyboard.press('Enter');
  const confirm=dialog.getByRole('button',{name:'Remove from library'});
  await confirm.focus();
  await confirm.press('Enter');
  await expect(dialog.getByRole('alert')).toHaveText('Library is temporarily unavailable.');
  await expect(confirm).toBeFocused();
  await confirm.press('Enter');
  await expect(dialog).toBeHidden();
  await expect(row).toHaveAttribute('aria-pressed','true');
  await expect(trash).toHaveCount(0);
  await expect(engine).toHaveValue('strata');
});

test.describe('touch devices',()=>{
  test.use({hasTouch:true,isMobile:true,viewport:{width:390,height:780}});
  test('offers a tappable trash button without hover',async({page})=>{
    await fixture(page);
    await page.goto('/');
    await page.getByRole('button',{name:'Library',exact:true}).tap();
    const trash=page.getByRole('button',{name:`Remove from library: ${small.name}`});
    await expect(trash).toHaveCSS('opacity','1');
    expect((await trash.boundingBox())!.width).toBeGreaterThanOrEqual(44);
    await trash.tap();
    await expect(page.getByRole('dialog',{name:'Remove from library?'})).toBeVisible();
  });
});
