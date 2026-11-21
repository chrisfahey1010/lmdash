import {test,expect} from '@playwright/test';
import {fixture,small,active} from './fixture';
for(const [width,height] of [[1920,1080],[3840,2160],[1280,720],[900,650],[390,780]]){
  test(`actions and long lists fit the ${width}×${height} workspace`,async({page})=>{
    await page.setViewportSize({width,height});const f=await fixture(page);f.run={...active};f.models.push(...Array.from({length:180},(_,i)=>({...small,id:`other-${i}`,name:`Other model ${i} with a very long filename`})));f.lines=Array.from({length:400},(_,i)=>`log/${i} ${'x'.repeat(180)}`);
    await page.goto('/');const action=page.getByRole('button',{name:'Switch model'});await expect(action).toBeEnabled();const wide=width>=1180;
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);
    if(wide){await expect(action).toBeInViewport({ratio:1});expect(await page.evaluate(()=>document.documentElement.scrollHeight<=window.innerHeight+1)).toBe(true);const library=page.getByRole('region',{name:'Model library'});await expect(library).toBeInViewport();}
    else{const nav=page.getByRole('navigation',{name:'Workspace panels'});await nav.getByRole('button',{name:'Library'}).click();await page.getByRole('button',{name:new RegExp(small.name)}).click();await expect(action).toBeVisible();await nav.getByRole('button',{name:'Monitor'}).click();await expect(page.getByRole('heading',{name:'Runtime journal'})).toBeVisible();await nav.getByRole('button',{name:'Configure'}).click();}
    await page.getByRole('button',{name:'Advanced settings'}).focus();await page.keyboard.press('Enter');await expect(page.getByRole('dialog')).toBeVisible();await page.getByRole('button',{name:'Copy command'}).scrollIntoViewIfNeeded();await page.keyboard.press('Escape');await expect(page.getByRole('button',{name:'Advanced settings'})).toBeFocused();
    if(width===1920)await page.screenshot({path:test.info().outputPath('desktop.png')});
  });
}
