import {test,expect} from '@playwright/test';
import type {Page} from '@playwright/test';
import {active,fixture} from './fixture';

const gib=1024**3;
const sample={total_bytes:32*gib,available_bytes:24*gib,used_bytes:8*gib};
async function ramFixture(page:Page){
  const f=await fixture(page);
  f.run={...active};
  const readings={ram:sample as typeof sample|null|undefined};
  await page.route('**/api/status',route=>route.fulfill({json:{
    run:f.run,services:f.services,gpu:{name:'Test GPU',used_bytes:6*gib,total_bytes:24*gib},ram:readings.ram,
  }}));
  return readings;
}

test('shows RAM available and updates the used meter on the status poll',async({page})=>{
  const readings=await ramFixture(page);
  await page.goto('/');
  const runtime=page.getByRole('region',{name:'Active runtime'});
  const ram=runtime.getByRole('meter',{name:'System RAM used'});
  await expect(runtime.getByText('24 GiB available',{exact:true})).toBeVisible();
  await expect(runtime.getByText('of 32 GiB',{exact:true})).toBeVisible();
  await expect(ram).toHaveAttribute('aria-valuemin','0');
  await expect(ram).toHaveAttribute('aria-valuemax','100');
  await expect(ram).toHaveAttribute('aria-valuenow','25');
  readings.ram={...sample,available_bytes:8*gib,used_bytes:24*gib};
  await expect(ram).toHaveAttribute('aria-valuenow','75');
  await expect(runtime.getByText('8 GiB available',{exact:true})).toBeVisible();
  await expect(runtime.getByRole('meter',{name:'GPU memory used'})).toHaveAttribute('aria-valuenow','25');
});

for(const [label,value] of [['null',null],['omitted',undefined]] as const){
  test(`reports RAM unavailable when telemetry is ${label}`,async({page})=>{
    const readings=await ramFixture(page);
    readings.ram=value;
    await page.goto('/');
    const runtime=page.getByRole('region',{name:'Active runtime'});
    await expect(runtime.getByRole('meter',{name:'GPU memory used'})).toBeVisible();
    await expect(runtime.getByText('No RAM telemetry reported',{exact:true})).toBeVisible();
    await expect(runtime.getByRole('meter',{name:'System RAM used'})).toHaveCount(0);
  });
}

for(const [width,height] of [[1920,1080],[1180,900],[390,780]]){
  test(`GPU and RAM meters fit side by side at ${width}px`,async({page})=>{
    await page.setViewportSize({width,height});
    await ramFixture(page);
    await page.goto('/');
    const gpu=page.getByRole('meter',{name:'GPU memory used'});
    const ram=page.getByRole('meter',{name:'System RAM used'});
    await expect(gpu).toBeInViewport({ratio:1});
    await expect(ram).toBeInViewport({ratio:1});
    const [g,m]=await Promise.all([gpu.boundingBox(),ram.boundingBox()]);
    expect(m!.x).toBeGreaterThanOrEqual(g!.x+g!.width);
    expect(Math.abs(m!.y-g!.y)).toBeLessThan(2);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    if(width>=1180){
      await expect(page.getByRole('button',{name:'Switch model'})).toBeInViewport({ratio:1});
      expect(await page.evaluate(()=>document.documentElement.scrollHeight)).toBeLessThanOrEqual(height+1);
    }
  });
}


test('Windows reports dedicated memory separately and clears stale counters',async({page})=>{
  const {windowsCapabilities}=await import('./fixture');
  await fixture(page);
  let failed=false;
  await page.route('**/api/status',route=>failed?route.abort():route.fulfill({json:{run:active,services:[],
    capabilities:{...windowsCapabilities,telemetry:{available:true,detail:null,reason:null}},
    gpu:{kind:'dedicated',name:'GPU',total_bytes:8*gib,used_bytes:2*gib,shared_capacity_bytes:16*gib},ram:sample}}));
  await page.goto('/');
  await expect(page.getByText('6 GiB dedicated free')).toBeVisible({timeout:2000});
  failed=true;
  await expect(page.getByRole('meter')).toHaveCount(0);
});
