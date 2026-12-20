const {test,expect}=require('@playwright/test');
test('original Hub views, secure login, ingestion, integrations, audit and mobile layout',async({page})=>{
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.goto('/workspace');await page.locator('#login-user').fill('admin');await page.locator('#login-password').fill(process.env.HUB_TEST_PASSWORD||'Local-browser-test-password-381!');await page.getByRole('button',{name:'Sign in',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Executive Cockpit',exact:true})).toBeVisible();
 await page.getByRole('button',{name:'AR Master Ledger',exact:false}).click();await expect(page.getByRole('heading',{name:'AR Master Ledger'})).toBeVisible();
 await page.getByRole('button',{name:'Data Ingestion Gateway',exact:false}).click();await page.getByRole('button',{name:'Load labelled demo feeds'}).click();await expect(page.locator('#feed-ar')).toHaveValue(/DEMO-INV-1001/);
 await page.getByRole('button',{name:'Integrations',exact:true}).last().click();await expect(page.getByRole('heading',{name:'Integration Settings'})).toBeVisible();
 await expect(page.getByLabel('API key',{exact:true})).toHaveValue('');
 await page.getByRole('button',{name:'Token Usage',exact:true}).click();await expect(page.getByRole('heading',{name:'Token Usage'})).toBeVisible();
 await page.getByRole('button',{name:'Audit Trail',exact:true}).click();await expect(page.getByRole('cell',{name:'session.login',exact:true}).first()).toBeVisible();
 await page.getByRole('button',{name:'Executive Cockpit',exact:true}).click();await page.screenshot({path:test.info().outputPath('hub-desktop.png'),fullPage:true});
 await page.setViewportSize({width:390,height:844});await expect(page.getByRole('heading',{name:'Executive Cockpit',exact:true})).toBeVisible();expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1)).toBeTruthy();await page.screenshot({path:test.info().outputPath('hub-mobile.png'),fullPage:true});
 await page.getByRole('button',{name:'Sign out',exact:true}).click();await expect(page.getByRole('heading',{name:'Sign in to your workspace'})).toBeVisible();await expect(page.locator('#feed-ar')).toHaveValue('');await expect(page.locator('#copilot-messages')).toBeEmpty();expect(errors).toEqual([]);
});
