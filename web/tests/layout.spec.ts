import {test,expect} from '@playwright/test';
import {fixture,small,large,active} from './fixture';

for(const width of [1180,1280,1920]){
  test(`MTP sits after the other common overrides at ${width}px`,async({page})=>{
    await page.setViewportSize({width,height:900});await fixture(page);await page.goto('/');
    await page.getByRole('button',{name:new RegExp(`^${large.name}`)}).click();
    const mtp=page.getByRole('switch',{name:'MTP',exact:true});
    const help=page.getByText('MTP support detected.',{exact:true});
    await expect(mtp).toBeEnabled();
    await expect(mtp).toHaveAccessibleDescription('MTP support detected.');
    const controls=await Promise.all([
      page.getByLabel('Context length').boundingBox(),page.getByLabel('Thinking mode').boundingBox(),
      page.getByLabel('Default reasoning effort').boundingBox(),mtp.boundingBox(),
    ]);
    const positions=controls.map(box=>({left:box!.x,right:box!.x+box!.width,center:box!.y+box!.height/2}));
    for(let i=1;i<positions.length;i++){
      expect(positions[i].left).toBeGreaterThan(positions[i-1].right);
      expect(Math.abs(positions[i].center-positions[0].center)).toBeLessThan(6);
    }
    const toggle=controls[3]!,note=(await help.boundingBox())!;
    expect(note.y).toBeGreaterThan(toggle.y+toggle.height);
    expect(note.y-(toggle.y+toggle.height)).toBeLessThan(16);
    expect(Math.abs(note.x-toggle.x)).toBeLessThan(3);
    // The fourth column must not clip the values shown in the neighboring fields.
    await page.getByLabel('Context length').fill('140000');
    await page.getByLabel('Thinking mode').selectOption('on');
    for(const field of [page.getByLabel('Context length'),page.getByLabel('Thinking mode'),page.getByLabel('Default reasoning effort')]){
      expect(await field.evaluate(el=>{
        const canvas=document.createElement('canvas').getContext('2d')!;
        const style=getComputedStyle(el);
        canvas.font=`${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const text=el instanceof HTMLSelectElement?el.selectedOptions[0].text:(el as HTMLInputElement).value;
        const available=el.getBoundingClientRect().width-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight)-parseFloat(style.borderLeftWidth)-parseFloat(style.borderRightWidth);
        return available-canvas.measureText(text).width;
      })).toBeGreaterThanOrEqual(0);
    }
    await mtp.check();await expect(mtp).toBeChecked();
  });
}

for(const [width,height] of [[1920,1080],[3840,2160],[1280,720],[900,650],[390,780]]){
  test(`actions and long lists fit the ${width}×${height} workspace`,async({page})=>{
    await page.setViewportSize({width,height});const f=await fixture(page);f.run={...active};f.models.push(...Array.from({length:180},(_,i)=>({...small,id:`other-${i}`,name:`Other model ${i} with a very long filename`})));f.lines=Array.from({length:400},(_,i)=>`log/${i} ${'x'.repeat(180)}`);
    await page.goto('/');const action=page.getByRole('button',{name:'Switch model'});await expect(action).toBeEnabled();const wide=width>=1180;
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);
    if(wide){await expect(action).toBeInViewport({ratio:1});expect(await page.evaluate(()=>document.documentElement.scrollHeight<=window.innerHeight+1)).toBe(true);const library=page.getByRole('region',{name:'Model library'});await expect(library).toBeInViewport();}
    else{const nav=page.getByRole('navigation',{name:'Workspace panels'});await nav.getByRole('button',{name:'Library'}).click();await page.getByRole('button',{name:new RegExp(`^${small.name}`)}).click();await expect(action).toBeVisible();await nav.getByRole('button',{name:'Monitor'}).click();await expect(page.getByRole('heading',{name:'Runtime journal'})).toBeVisible();await nav.getByRole('button',{name:'Configure'}).click();}
    const advanced=page.getByRole('region',{name:'Advanced settings'});
    await expect(advanced.getByRole('heading',{name:'Advanced settings'})).toBeAttached();
    const copy=advanced.getByRole('button',{name:'Copy command'});
    await expect(copy).toBeEnabled();await copy.focus();
    await expect(copy).toBeFocused();await expect(copy).toBeInViewport();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    if(wide)await expect(action).toBeInViewport({ratio:1});
    await page.getByRole('switch',{name:'MTP',exact:true}).scrollIntoViewIfNeeded();
    if(width===1920)await page.screenshot({path:test.info().outputPath('desktop.png')});
  });
}
