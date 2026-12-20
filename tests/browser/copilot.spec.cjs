const {test,expect}=require('@playwright/test');
async function login(page){await page.goto('/workspace');await expect(page.locator('.login-logo')).toBeVisible();expect(await page.locator('.login-logo').evaluate(img=>img.complete&&img.naturalWidth>0)).toBeTruthy();await page.screenshot({path:test.info().outputPath('login-real-logo.png'),fullPage:true});await page.locator('#login-user').fill('admin');await page.locator('#login-password').fill(process.env.HUB_TEST_PASSWORD||'Local-browser-test-password-381!');await page.getByRole('button',{name:'Sign in',exact:true}).click();await expect(page.locator('#app-shell')).toBeVisible();}
test('login uses the real logo; Copilot accepts hi, shows activity and readable validation errors',async({page})=>{
 let calls=0;
 await page.route('**/api/v1/copilot',async route=>{calls++;const body=route.request().postDataJSON();if(calls===1){expect(body.question).toBe('hi');await new Promise(resolve=>setTimeout(resolve,500));await route.fulfill({json:{answer:'Hello. I can help review the invoices visible in your workspace.'}});}else await route.fulfill({status:422,json:{detail:[{type:'string_too_long',loc:['body','question'],msg:'String should have at most 3000 characters',input:'PRIVATE INPUT'}]}});});
 await login(page);await page.locator('#copilot-toggle').click();await expect(page.locator('#copilot-input')).toBeFocused();await page.locator('#copilot-input').fill('hi');await page.getByRole('button',{name:'Ask AI',exact:true}).click();await expect(page.locator('[data-state="pending"]')).toContainText('Checking your');await expect(page.getByRole('button',{name:'Asking…',exact:true})).toBeDisabled();await expect(page.locator('[data-state="complete"]')).toContainText('Hello.');
 await page.locator('#copilot-input').fill('test error');await page.getByRole('button',{name:'Ask AI',exact:true}).click();await expect(page.locator('[data-state="error"]')).toHaveText('Please shorten your message to 3,000 characters.');await expect(page.locator('#copilot-messages')).not.toContainText('string_too_long');await expect(page.locator('#copilot-messages')).not.toContainText('PRIVATE INPUT');await expect(page.locator('#copilot-input')).toHaveValue('test error');
 await page.setViewportSize({width:390,height:844});expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBeTruthy();await page.screenshot({path:test.info().outputPath('copilot-mobile.png'),fullPage:true});
});
test('sign out clears an in-flight Copilot request and conversation',async({page})=>{
 let release;const held=new Promise(resolve=>release=resolve);await page.route('**/api/v1/copilot',async route=>{await held;await route.fulfill({json:{answer:'A late private answer'}}).catch(()=>{});});
 await login(page);await page.locator('#copilot-toggle').click();await page.locator('#copilot-input').fill('hi');await page.getByRole('button',{name:'Ask AI',exact:true}).click();await expect(page.locator('[data-state="pending"]')).toBeVisible();await page.getByRole('button',{name:'Sign out',exact:true}).click();release();await expect(page.getByRole('heading',{name:'Sign in to your workspace'})).toBeVisible();await expect(page.locator('#copilot-messages')).toBeEmpty();await expect(page.locator('#copilot-input')).toHaveValue('');await expect(page.locator('#copilot-form')).not.toHaveAttribute('aria-busy','true');
});
test('real Azure Copilot answers hi and a grounded invoice question with recorded usage',async({page})=>{
 test.skip(process.env.HUB_LIVE_AI!=='1','Explicit live-AI validation only; incurs provider token usage.');test.setTimeout(360000);
 await login(page);await page.locator('#curr-usd-btn').click();const before=await (await page.request.get('/api/v1/usage')).json();const ws=await (await page.request.get('/api/v1/workspace?currency=USD')).json();
 await page.locator('#copilot-toggle').click();await page.locator('#copilot-input').fill('hi');await page.getByRole('button',{name:'Ask AI',exact:true}).click();await expect(page.locator('[data-state="complete"]')).toHaveCount(1,{timeout:170000});await expect(page.locator('[data-state="error"]')).toHaveCount(0);
 await page.locator('#copilot-input').fill('Summarize the visible USD invoices. Cite at least one invoice number if any are available, and distinguish open invoices from confirmed payments.');await page.getByRole('button',{name:'Ask AI',exact:true}).click();await expect(page.locator('[data-state="complete"]')).toHaveCount(2,{timeout:170000});const answer=await page.locator('[data-state="complete"]').last().innerText();if(ws.invoices.length)expect(ws.invoices.some(i=>answer.includes(i.invoice_number))).toBeTruthy();const after=await (await page.request.get('/api/v1/usage')).json();expect(after.total_tokens).toBeGreaterThan(before.total_tokens);expect(after.requests).toBeGreaterThanOrEqual(before.requests+4);await page.screenshot({path:test.info().outputPath('copilot-real-azure.png'),fullPage:true});console.log(JSON.stringify({real_copilot:true,messages:2,provider_calls:after.requests-before.requests,actual_tokens:after.total_tokens-before.total_tokens,invoice_reference_verified:ws.invoices.length>0}));
});
test('Copilot formats recommendations and tables without executing model-supplied HTML or links',async({page})=>{
 await page.route('**/api/v1/copilot',route=>route.fulfill({json:{answer:'### Customer next steps\n\n**Kaveri**: review `KAV-1`.\n\n- Confirm payment allocation.\n- Keep the dispute hold.\n\n| Customer | Next step |\n| --- | --- |\n| Orion | Review evidence |\n\n<img src=x onerror="window.chatExecuted=true">\n[unsafe](javascript:alert)\n\n[Reference](https://example.com/evidence)'}}));
 await login(page);await page.locator('#copilot-toggle').click();await page.locator('#copilot-input').fill('Recommend customer next steps');await page.getByRole('button',{name:'Ask AI',exact:true}).click();
 const answer=page.locator('[data-state="complete"]');await expect(answer.locator('h3')).toHaveText('Customer next steps');await expect(answer.locator('strong')).toHaveText('Kaveri');await expect(answer.locator('li')).toHaveCount(2);await expect(answer.locator('table tbody td')).toHaveText(['Orion','Review evidence']);await expect(answer.locator('code')).toHaveText('KAV-1');await expect(answer).not.toContainText('**Kaveri**');await expect(answer.locator('img,script')).toHaveCount(0);await expect(answer.locator('a')).toHaveCount(1);await expect(answer.locator('a')).toHaveAttribute('href','https://example.com/evidence');expect(await page.evaluate(()=>window.chatExecuted)).toBeUndefined();
 await page.setViewportSize({width:390,height:844});expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBeTruthy();await page.screenshot({path:test.info().outputPath('formatted-copilot-mobile.png'),fullPage:true});
});

test('Workspace Copilot maximizes and restores without losing the conversation', async ({page}) => {
  await page.route('**/api/v1/copilot', route => route.fulfill({json: {answer: 'Kaveri Agro has two open invoices.'}}));
  await login(page);
  await page.locator('#copilot-toggle').click();
  const panel = page.locator('#copilot-panel');
  const input = page.locator('#copilot-input');
  await input.fill('Give a summary of Kaveri Agro.');
  await page.getByRole('button', {name: 'Ask AI', exact: true}).click();
  await expect(panel.locator('[data-state="complete"]')).toContainText('Kaveri Agro');
  await input.fill('Which invoices are overdue?');
  const docked = await panel.boundingBox();

  await page.getByRole('button', {name: 'Maximize', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Restore', exact: true})).toBeVisible();
  const maximized = await panel.boundingBox();
  expect(maximized.width).toBeGreaterThan(docked.width);
  expect(maximized.height).toBeGreaterThan(docked.height);
  await expect(panel.locator('[data-state="complete"]')).toContainText('Kaveri Agro');
  await expect(input).toHaveValue('Which invoices are overdue?');

  await page.getByRole('button', {name: 'Restore', exact: true}).click();
  expect((await panel.boundingBox()).width).toBe(docked.width);
  await page.setViewportSize({width: 390, height: 844});
  await page.getByRole('button', {name: 'Maximize', exact: true}).click();
  const mobile = await panel.boundingBox();
  expect(mobile.x).toBeGreaterThanOrEqual(0);
  expect(mobile.x + mobile.width).toBeLessThanOrEqual(390);
  await expect(input).toBeInViewport();
  await input.press('Escape');
  await expect(page.getByRole('button', {name: 'Maximize', exact: true})).toBeFocused();
  await expect(input).toHaveValue('Which invoices are overdue?');
});
