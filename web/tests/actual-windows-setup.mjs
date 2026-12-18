import assert from 'node:assert/strict';
import {chromium,expect} from '@playwright/test';

// Production bundle against the source boot gate, no Playwright API fixtures.
const [origin,folder,foreign]=process.argv.slice(2);
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
const browser=await chromium.launch({executablePath:process.env.CHROME_BIN});
try {
  const page=await browser.newPage({viewport:{width:1180,height:720}});
  const posts=[],errors=[];
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/*',route=>{
    const req=route.request(),url=new URL(req.url());
    if(url.origin!==origin){errors.push(url.origin);return route.abort();}
    if(req.method()==='POST'){
      posts.push(url.pathname);
      if(!['/api/setup/test-connection','/api/setup/folder','/api/library/scan'].includes(url.pathname)){
        errors.push(url.pathname);return route.abort();
      }
    }
    return route.continue();
  });
  const click=name=>page.getByRole('button',{name,exact:true}).click({timeout:5000});
  await page.goto(origin);
  await click('Get started');
  await click('Run a model on this computer');
  await expect(page.getByText(/Available models: 0/)).toBeVisible();
  await click('Connect a running server');
  await page.getByLabel('Local server port').fill(foreign);
  await click('Test connection');
  await expect(page.getByText(/could not identify the process/)).toBeVisible();
  await expect(page.getByRole('button',{name:'Connect (observe-only)'})).toBeDisabled();
  await click('Skip for now');
  await click('Set model folder');
  await page.getByLabel('Model folder path').fill(folder);
  await click('Review folder');
  await expect(page.getByRole('dialog')).toContainText(folder);
  await click('Save folder');
  await expect(page.getByRole('dialog')).toBeHidden();
  assert.deepEqual(posts,['/api/setup/test-connection','/api/setup/folder','/api/setup/folder']);
  await click('Scan folder');
  await expect(page.getByText('Scan complete · 1 indexed')).toBeVisible();
  await page.reload();
  await expect(page.getByRole('button',{name:'Change model folder'})).toBeVisible();
  await expect(page.getByLabel('GPU layers',{exact:true})).toBeVisible();
  assert.deepEqual(posts.slice(3),['/api/library/scan']);
  assert.deepEqual(errors,[]);
} finally {await browser.close();}
