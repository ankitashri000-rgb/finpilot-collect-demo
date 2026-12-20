// FinPilot Collect UI. Every /api/v1/** call is mocked with fixtures that follow plan section 5.
// Run: npx playwright test -c playwright.collect.config.cjs
const {test, expect} = require('@playwright/test');
const fs = require('node:fs');
const path = require('node:path');

const FIXTURES = path.join(__dirname, 'fixtures', 'collect');
const SCREENS = path.join(__dirname, '..', '..', 'artifacts', 'collect-ui', 'screens');
const CSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'";
const NOW = '2026-11-30T04:12:00Z';
const PASSWORD = 'demo-password';
const FORBIDDEN = ['discount', 'waive', 'waiver', 'write off', 'write-off', 'legal', 'lawyer', 'court', 'penalty', 'penalties', 'police', 'sue', 'threat'];
const STEP_SCHEDULE = [1, 2, 4, 5, 6, 7, 8, 9, 10];

const load = (name) => JSON.parse(fs.readFileSync(path.join(FIXTURES, name), 'utf8'));
const clone = (value) => JSON.parse(JSON.stringify(value));

test.use({timezoneId: 'Asia/Kolkata', locale: 'en-GB', viewport: {width: 1920, height: 1080}});

// Served at /collect.html by the static server (collect config) or at / by the real app (classic config).
const entryPath = () => (test.info().config.metadata && test.info().config.metadata.collectEntry) || '/';

let problems = [];

test.beforeEach(async ({page}) => {
  problems = [];
  page.on('pageerror', (error) => problems.push(`pageerror: ${error.message}`));
  page.on('console', (message) => {
    const text = message.text();
    // Chromium logs every 4xx/5xx fetch as "Failed to load resource"; the mocks return those on purpose.
    if (message.type() === 'error' && !text.startsWith('Failed to load resource')) problems.push(`console: ${text}`);
    if (message.type() === 'warning' && /icon name was not found|lucide/i.test(text)) problems.push(`icon: ${text}`);
  });
  // Enforce the production CSP even on the static test server.
  await page.route((url) => url.pathname === entryPath(), async (route) => {
    const response = await route.fetch();
    const headers = response.headers();
    if (!headers['content-security-policy']) headers['content-security-policy'] = CSP;
    await route.fulfill({response, headers});
  });
});

test.afterEach(async () => {
  expect(problems, 'console errors, page errors or missing icons').toEqual([]);
});

function indusPaidVariant(base, jobId, extra) {
  const run = clone(base);
  run.run_id = 'COLLECT-' + jobId.replace(/^COLLECT-JOB-/, '') + 'ex';
  run.job_id = jobId;
  const indus = run.customers.find((c) => c.customer_id === 'DEMO-C06');
  Object.assign(indus, {
    step: 'verify_claim', step_label: 'Verify payment claim', severity: 'attention', draft: null,
    reason: 'Arjun Malhotra says DEMO-INV-6001 was paid yesterday with UTR DEMO-UTR-77, but no bank credit matches yet. Priya Nair checks the claim before anyone chases.',
    evidence: [{source_id: 'MAIL-EXTRA-1', signal_type: 'payment_claim', quote: extra.body.slice(0, 120), received_at: '2026-11-30T03:40:00Z', sender: 'payables@indus-logistics.example'}],
  });
  Object.assign(indus.invoices[0], {step: 'verify_claim', step_label: 'Verify payment claim', note: 'Customer says paid, no matching credit'});
  const order = ['DEMO-C05', 'DEMO-C07', 'DEMO-C08', 'DEMO-C09', 'DEMO-C03', 'DEMO-C06', 'DEMO-C04', 'DEMO-C01', 'DEMO-C02', 'DEMO-C10'];
  run.customers.sort((a, b) => order.indexOf(a.customer_id) - order.indexOf(b.customer_id));
  Object.assign(run.tiles, {chases_stopped: 7, follow_ups: 3, needs_person: 5, emails_read: 10});
  run.needs_person.push({kind: 'verify_claim', title: 'Indus Logistics says DEMO-INV-6001 is paid, but no bank credit matches', detail: 'MAIL-EXTRA-1 · UTR DEMO-UTR-77', owner: 'Priya Nair', source_id: 'MAIL-EXTRA-1'});
  run.signals_summary.payment_claim = 2;
  run.drafts_summary = {proposed: 3, approved: 0, rejected: 0};
  run.receipt.value_breakdown = [
    {label: 'Payments applied', count: 2, minutes_each: 4},
    {label: 'Follow-ups drafted', count: 3, minutes_each: 10},
    {label: 'Emails read', count: 10, minutes_each: 3},
  ];
  run.receipt.minutes_saved = 68;
  run.teams.preview.facts = [
    {label: 'Cash matched', value: '₹2,98,000.00'}, {label: 'Chases stopped', value: '7'},
    {label: 'Follow-ups drafted', value: '3'}, {label: 'Needs a person', value: '5'},
  ];
  return run;
}

function standardRerun(base, jobId) {
  const run = clone(base);
  run.run_id = 'COLLECT-' + jobId.replace(/^COLLECT-JOB-/, '') + 'rr';
  run.job_id = jobId;
  return run;
}

function draftLinks(draft) {
  const q = (value) => encodeURIComponent(value);
  return {
    outlook_url: `https://outlook.office.com/mail/deeplink/compose?to=${q(draft.to)}&subject=${q(draft.subject)}&body=${q(draft.body)}`,
    mailto_url: `mailto:${draft.to}?subject=${q(draft.subject)}&body=${q(draft.body)}`,
  };
}

function draftProblem(subject, body) {
  if (subject.length < 5 || subject.length > 140) return 'The subject must be 5 to 140 characters.';
  if (body.length < 80 || body.length > 1200) return 'The message must be 80 to 1,200 characters.';
  const lower = body.toLowerCase() + ' ' + subject.toLowerCase();
  const word = FORBIDDEN.find((w) => new RegExp(`\\b${w}\\b`).test(lower));
  return word ? `The draft failed its checks: it mentions "${word}", which drafts may not offer.` : '';
}

async function mockApi(page, options = {}) {
  const fx = {me: load('me.json'), overview: load('overview.json'), run: load('run.json'), job: load('job.json'), costs: load('costs.json'), ask: load('ask.json')};
  const s = {
    signedIn: options.signedIn !== false,
    user: {...fx.me, ...(options.user || {})},
    overview: fx.overview,
    run: options.withRun === false ? null : fx.run,
    jobs: new Map(),
    jobCount: 0,
    calls: [],
    unexpected: [],
    failures: options.failures || {},
    schedule: options.schedule || STEP_SCHEDULE,
    failAt: options.failAt || 0,
    activeJobId: null,
  };
  if (options.teamsPosted && s.run) Object.assign(s.run.teams, {configured: true, posted: true, posted_at: '2026-11-30T03:31:09Z'});

  const newJob = (extras) => {
    s.jobCount += 1;
    const jobId = `COLLECT-JOB-${(0x7d1e2f + s.jobCount).toString(16)}`;
    const paid = extras.find((m) => m.sender_email === 'ar@indus-logistics.example' && /paid/i.test(m.body));
    const nextRun = paid ? indusPaidVariant(fx.run, jobId, paid) : standardRerun(fx.run, jobId);
    s.jobs.set(jobId, {jobId, polls: 0, nextRun, returned: []});
    s.activeJobId = jobId;
    return jobId;
  };
  if (options.activeJob) newJob([]);

  const jobPayload = (job, state, visible) => {
    const steps = fx.job.steps.slice(0, visible);
    const usage = visible ? fx.job.usage[visible - 1] : fx.job.usage[0];
    return {
      job_id: job.jobId, state, created_at: fx.job.created_at,
      elapsed_seconds: visible ? steps[visible - 1].seconds + 0.4 : 0.2,
      steps, usage, run_id: state === 'complete' ? job.nextRun.run_id : null,
      error: state === 'failed' ? (options.failError || 'The model service did not answer.') : null,
    };
  };

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const p = url.pathname.replace(/^\/api\/v1/, '');
    const method = request.method();
    let body = null;
    try { body = request.postDataJSON(); } catch { body = request.postData(); }
    s.calls.push({method, path: p, body});
    const json = (status, data) => route.fulfill({status, contentType: 'application/json', body: JSON.stringify(data)});
    const failure = s.failures[`${method} ${p}`];
    if (failure && failure.times > 0) {
      failure.times -= 1;
      return json(failure.status, {detail: failure.detail});
    }
    let m;
    if (method === 'POST' && p === '/auth/login') {
      if (!body || body.password !== PASSWORD) return json(401, {detail: 'Invalid username or password.'});
      s.signedIn = true;
      return json(200, {user: body.username, role: s.user.role, token: 'mock-session-token'});
    }
    if (method === 'GET' && p === '/auth/me') return s.signedIn ? json(200, s.user) : json(401, {detail: 'Sign in required.'});
    if (method === 'POST' && p === '/auth/logout') {
      s.signedIn = false;
      return json(200, {success: true});
    }
    if (!s.signedIn) return json(401, {detail: 'Session expired. Sign in again.'});
    if (method === 'GET' && p === '/collect/overview') {
      return json(200, {...s.overview, can_refresh_sample_data: true, latest_run_id: s.run ? s.run.run_id : null, active_job: s.activeJobId ? {job_id: s.activeJobId, state: 'running'} : null});
    }
    if (method === 'GET' && p === '/collect/connections') return json(200, {morning_source: 'synthetic', netsuite_read_enabled: false});
    if (method === 'POST' && p === '/collect/emails/parse') return json(200, {
      sender_email: 'ar@indus-logistics.example', subject: 'Payment for DEMO-INV-6001',
      body: 'We paid DEMO-INV-6001 yesterday.', internet_message_id: '<payment-6001@indus-logistics.example>', sent_at: '2026-11-29T12:00:00Z',
    });
    if (method === 'GET' && p === '/collect/runs/latest') return s.run ? json(200, s.run) : json(404, {detail: 'No morning run yet.'});
    if (method === 'POST' && p === '/collect/run') {
      if (s.activeJobId) return json(409, {detail: 'A morning run is already in progress.'});
      return json(202, {job_id: newJob((body && body.imported_messages) || []), state: 'queued'});
    }
    if (method === 'GET' && (m = p.match(/^\/collect\/jobs\/([^/]+)$/))) {
      const job = s.jobs.get(decodeURIComponent(m[1]));
      if (!job) return json(404, {detail: 'Job not found.'});
      job.polls += 1;
      if (s.failAt && job.polls >= s.failAt) {
        s.activeJobId = null;
        return json(200, jobPayload(job, 'failed', Math.min(s.failAt, fx.job.steps.length)));
      }
      const visible = s.schedule[job.polls - 1];
      if (visible === undefined) {
        s.run = job.nextRun;
        s.activeJobId = null;
        job.returned.push('complete');
        return json(200, jobPayload(job, 'complete', fx.job.steps.length));
      }
      job.returned.push(visible);
      return json(200, jobPayload(job, 'running', visible));
    }
    if (method === 'GET' && (m = p.match(/^\/collect\/runs\/([^/]+)\/netsuite-import\.csv$/))) {
      if (!s.run || !s.run.cash_application.csv_ready) return json(409, {detail: 'Approve the cash application first.'});
      return route.fulfill({
        status: 200,
        headers: {'content-type': 'text/csv; charset=utf-8', 'content-disposition': `attachment; filename="netsuite-import-${s.run.run_id}.csv"`},
        body: 'External ID,Customer,Invoice,Amount,TDS\nDEMO-BANK-1,Kaveri Agro,DEMO-INV-1001,120000.00,0.00\nDEMO-BANK-1,Kaveri Agro,DEMO-INV-1002,80000.00,0.00\nDEMO-BANK-2,Orion Technologies,DEMO-INV-2001,98000.00,2000.00\n',
      });
    }
    if (method === 'GET' && (m = p.match(/^\/collect\/runs\/([^/]+)$/))) {
      return s.run && s.run.run_id === decodeURIComponent(m[1]) ? json(200, s.run) : json(404, {detail: 'Run not found.'});
    }
    if (method === 'POST' && (m = p.match(/^\/collect\/drafts\/([^/]+)\/decision$/))) {
      const id = decodeURIComponent(m[1]);
      const customer = s.run && s.run.customers.find((c) => c.draft && c.draft.draft_id === id);
      if (!customer) return json(404, {detail: 'Draft not found.'});
      const draft = customer.draft;
      if (draft.state !== 'proposed') return json(409, {detail: `This draft is already ${draft.state}.`});
      if (body.action === 'reject') {
        if (!body.note || !String(body.note).trim()) return json(422, {detail: 'Add a note to reject a draft.'});
        Object.assign(draft, {state: 'rejected', note: String(body.note).trim(), decided_by: s.user.id, decided_at: NOW});
      } else if (body.action === 'edit') {
        const problem = draftProblem(body.subject, body.body);
        if (problem) return json(422, {detail: problem});
        Object.assign(draft, {subject: body.subject, body: body.body, edited: true});
      } else if (body.action === 'approve') {
        Object.assign(draft, {state: 'approved', decided_by: s.user.id, decided_at: NOW}, draftLinks(draft));
      } else {
        return json(422, {detail: 'Unknown action.'});
      }
      return json(200, draft);
    }
    if (method === 'POST' && (m = p.match(/^\/collect\/runs\/([^/]+)\/cash\/approve$/))) {
      if (!['admin', 'controller'].includes(s.user.role)) return json(403, {detail: 'Controller approval required.'});
      const cash = s.run.cash_application;
      for (const proposal of cash.proposals) if (cash.approvable_ids.includes(proposal.proposal_id)) proposal.state = 'approved';
      cash.approved_count = cash.approvable_ids.length;
      cash.approvable_ids = [];
      cash.csv_ready = true;
      return json(200, {cash_application: cash});
    }
    if (method === 'POST' && (m = p.match(/^\/collect\/runs\/([^/]+)\/teams$/))) return json(409, {detail: 'Teams is not configured.'});
    if (method === 'POST' && p === '/collect/ask') {
      const question = String((body && body.question) || '');
      if (question.length < 2 || question.length > 500) return json(422, {detail: 'Ask a question between 2 and 500 characters.'});
      return json(200, fx.ask);
    }
    if (method === 'GET' && p === '/collect/costs') return json(200, fx.costs);
    s.unexpected.push(`${method} ${p}`);
    return json(404, {detail: 'Not found.'});
  });
  return s;
}

async function open(page, hash = '') {
  await page.goto(entryPath() + hash);
}

async function shot(page, name, options = {}) {
  fs.mkdirSync(SCREENS, {recursive: true});
  await page.evaluate(() => document.fonts && document.fonts.ready);
  await page.waitForTimeout(450);
  // Toasts are transient; keep them out of the saved screenshots.
  await page.screenshot({path: path.join(SCREENS, `${name}.png`), animations: 'disabled', style: '.toasts { display: none !important; }', ...options});
}

async function noHorizontalScroll(page) {
  const size = await page.evaluate(() => ({scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth}));
  expect(size.scroll, 'page must not scroll horizontally').toBeLessThanOrEqual(size.client);
}

async function tilesInOneRow(page) {
  const tops = await page.locator('[data-tile]').evaluateAll((tiles) => tiles.map((tile) => tile.offsetTop));
  expect(tops).toHaveLength(4);
  expect(new Set(tops).size, `tile tops ${tops.join(', ')}`).toBe(1);
}

const tile = (page, key) => page.locator(`[data-tile="${key}"]`);
const customerButton = (page, name) => page.locator('button.cust[data-customer-id]').filter({hasText: name});
const reviewTab = (page) => page.locator('.tab[data-route="review"]');
const decisions = (api) => api.calls.filter((call) => call.path.endsWith('/decision'));

test('sign in, session check and the five-step strip before the first run', async ({page}) => {
  const api = await mockApi(page, {signedIn: false, withRun: false});
  await open(page);
  await expect(page.getByRole('heading', {name: 'FinPilot Collect'})).toBeVisible();
  await expect(page.getByText('The morning collections agent')).toBeVisible();
  await expect(page.locator('#login-error')).toBeHidden();
  await shot(page, 'login-1920');

  await page.getByLabel('Username').fill('admin');
  await page.getByLabel('Password').fill('not-the-password');
  await page.getByRole('button', {name: 'Sign in'}).click();
  await expect(page.locator('#login-error')).toHaveText('Invalid username or password.');

  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByRole('button', {name: 'Sign in'}).click();
  await expect(page.getByRole('heading', {level: 1})).toHaveText('Clear overnight cash and prepare every follow-up');
  expect(api.calls.filter((c) => c.path === '/auth/login').map((c) => c.body)).toEqual([
    {username: 'admin', password: 'not-the-password'},
    {username: 'admin', password: PASSWORD},
  ]);
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'before');
  await expect(page.getByText('Monday, 30 November 2026')).toBeVisible();
  await expect(page.locator('#dataset-line')).toHaveText('12 open invoices (₹11,92,000.00) · 3 bank credits · 9 customer emails');
  await expect(page.getByRole('heading', {name: 'What the agent does'})).toBeVisible();
  await expect(page.locator('.strip-step')).toHaveCount(5);
  await expect(page.locator('.strip-title')).toHaveText(['Read', 'Apply cash', 'Read the emails', 'Decide the next step', 'Draft for approval']);
  await expect(page.locator('#user-name')).toHaveText('Workspace Administrator');
  await expect(page.locator('.chip-demo')).toHaveText('Sample data');
  await expect(page.getByRole('link', {name: 'Full workspace ↗'})).toHaveAttribute('href', '/workspace');
  await expect(page.locator('.footer')).toHaveText('Version 1.0 · Azure Container Apps · AI-Powered Collections');
  expect(api.calls.some((c) => c.path === '/collect/runs/latest')).toBe(true);
  await noHorizontalScroll(page);
  await shot(page, 'today-before-1920');

  await page.getByRole('button', {name: 'Sign out'}).click();
  await expect(page.getByRole('button', {name: 'Sign in'})).toBeVisible();
  expect(api.calls.some((c) => c.method === 'POST' && c.path === '/auth/logout')).toBe(true);
  expect(api.unexpected).toEqual([]);
});

test('the morning run streams its steps live, then shows the tiles', async ({page}) => {
  const api = await mockApi(page, {withRun: false});
  await open(page, '#today');
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'before');
  await page.getByRole('button', {name: 'Run morning agent'}).click();
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'running');
  expect(api.calls.find((c) => c.path === '/collect/run').body).toEqual({reset_demo: true, imported_messages: []});

  const steps = page.locator('.timeline [data-step-index]');
  await expect.poll(() => steps.count(), {timeout: 15000}).toBeGreaterThanOrEqual(6);
  await expect(page.locator('.step.is-current .spinner')).toBeVisible();
  await expect(page.locator('.step.is-current')).toHaveCount(1);
  await expect(page.locator('#run-elapsed')).toHaveText(/^\d+:\d\d$/);
  await expect(page.locator('#counter-cost')).toHaveText(/^\$0\.0\d+$/);
  await expect(page.locator('#counter-calls')).not.toHaveText('0');
  await expect(page.getByText('Ignored instructions in MAIL-DEMO-8')).toBeVisible();
  await shot(page, 'today-running-1920');

  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'after', {timeout: 20000});
  const job = [...api.jobs.values()][0];
  expect(job.returned.length).toBeGreaterThanOrEqual(9);
  expect(job.returned.at(-1)).toBe('complete');
  const counts = job.returned.slice(0, -1);
  expect(counts).toEqual([...counts].sort((a, b) => a - b));
  expect(api.calls.filter((c) => c.path.startsWith('/collect/jobs/')).length).toBe(job.returned.length);
  expect(api.calls.some((c) => c.path === `/collect/runs/${job.nextRun.run_id}`)).toBe(true);

  await expect(tile(page, 'cash_matched')).toHaveAttribute('data-value', '298000.00');
  await expect(tile(page, 'cash_matched').locator('.tile-value')).toHaveText('₹2,98,000.00');
  await expect(tile(page, 'chases_stopped').locator('.tile-value')).toHaveText('6');
  await expect(tile(page, 'follow_ups').locator('.tile-value')).toHaveText('4');
  await expect(tile(page, 'needs_person').locator('.tile-value')).toHaveText('4');
  await expect(tile(page, 'cash_matched')).toContainText('3 invoices cleared · 2 payments applied');
  await expect(page.getByRole('heading', {level: 1})).toHaveText('4 follow-ups are ready for approval');
  await expect(page.locator('.need')).toHaveCount(4);
  await expect(page.locator('.receipt')).toContainText('≈ 75 min');
  await expect(page.locator('.receipt')).toContainText('$0.096');
  await expect(page.locator('.receipt')).toContainText('46,200 (20,000 cached)');
  await expect(page.locator('.receipt')).toContainText('Follow-ups drafted: 4 × 10 min');
  await expect(page.locator('.teams-frame')).toContainText('FinPilot Collect · Morning brief');
  await expect(page.locator('.teams-frame')).toContainText('Rajesh Verma: Meghna Pharma (Escalate), Coastal Foods (Firm reminder)');
  await expect(page.locator('#review-count')).toHaveText('4');
  await tilesInOneRow(page);
  await noHorizontalScroll(page);
  await shot(page, 'today-after-1920');
  await shot(page, 'today-after-1920-full', {fullPage: true});

  await tile(page, 'follow_ups').click();
  await expect(page).toHaveURL(/#review$/);
  await expect(page.locator('[data-filter="needs"]')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('.cust')).toHaveCount(4);
  expect(api.unexpected).toEqual([]);
});

test('a run in progress resumes after a reload, and a failed run explains itself', async ({page}) => {
  const api = await mockApi(page, {withRun: false, activeJob: true, schedule: [3, 6]});
  await open(page);
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'running');
  await expect(page.locator('.timeline [data-step-index]')).not.toHaveCount(0);
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'after', {timeout: 15000});
  await expect(tile(page, 'follow_ups').locator('.tile-value')).toHaveText('4');

  api.failAt = 2;
  api.schedule = [2, 3, 4];
  await page.getByRole('button', {name: 'Run morning agent'}).click();
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'failed', {timeout: 15000});
  await expect(page.locator('#run-error')).toHaveText('The model service did not answer.');
  await expect(page.getByRole('button', {name: 'Run again'})).toBeVisible();
  await page.getByRole('button', {name: 'Show the last completed run'}).click();
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'after');
});

test('API errors are shown in plain words with a way to retry', async ({page}) => {
  const api = await mockApi(page, {failures: {'GET /collect/overview': {status: 500, detail: 'The database is busy. Try again in a moment.', times: 1}}});
  await open(page);
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'error');
  await expect(page.getByText('The database is busy. Try again in a moment.')).toBeVisible();
  await page.getByRole('button', {name: 'Try again'}).click();
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'after');

  api.failures['POST /collect/run'] = {status: 429, detail: 'This month’s token budget is used up. Ask an administrator to raise it.', times: 1};
  await page.getByRole('button', {name: 'Run morning agent'}).click();
  await expect(page.locator('#run-notice')).toHaveText('This month’s token budget is used up. Ask an administrator to raise it.');
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'after');

  api.failures['GET /collect/overview'] = {status: 401, detail: 'Session expired. Sign in again.', times: 1};
  api.signedIn = false;
  await page.reload();
  await expect(page.getByRole('button', {name: 'Sign in'})).toBeVisible();
});

test('Review groups customers by account manager, filters them and shows the detail', async ({page}) => {
  await mockApi(page);
  await open(page, '#review');
  await expect(page.locator('#view-review')).toHaveAttribute('data-state', 'ready');
  await expect(page.locator('.cust')).toHaveCount(10);
  await expect(page.locator('.group-head > span:first-child')).toHaveText(['Rajesh Verma', 'Priya Nair']);
  await expect(page.locator('.proposal')).toHaveCount(4);
  await expect(page.locator('.cash-summary')).toHaveText('2 payments ready to apply · ₹2,98,000.00');

  await page.locator('[data-filter="needs"]').click();
  await expect(page.locator('.cust-name')).toHaveText(['Meghna Pharma', 'Coastal Foods', 'Zenith Software', 'Indus Logistics']);
  await page.locator('[data-filter="stopped"]').click();
  await expect(page.locator('.cust-name')).toHaveText(['Apex Retail', 'Lotus Industries', 'Kaveri Agro', 'Sunrise Retail', 'Orion Technologies']);
  await page.locator('[data-filter="all"]').click();

  await customerButton(page, 'Kaveri Agro').click();
  await expect(page.locator('#detail-name')).toHaveText('Kaveri Agro');
  await expect(page.locator('[data-outcome="no_chase"]')).toContainText('No chase: paid');
  await expect(page.locator('[data-outcome="no_chase"]')).toContainText('DEMO-BANK-1 (₹2,00,000.00) covers both invoices.');
  await expect(page.locator('.quote')).toContainText('MAIL-DEMO-1');

  await customerButton(page, 'Meghna Pharma').click();
  await expect(customerButton(page, 'Meghna Pharma')).toHaveAttribute('aria-pressed', 'true');
  const detail = page.locator('#customer-detail');
  await expect(detail.locator('#detail-name')).toHaveText('Meghna Pharma');
  await expect(detail.locator('.detail-name-row .chip')).toHaveText('Escalate');
  await expect(detail.locator('.chip.sev-high').first()).toBeVisible();
  await expect(detail.locator('.why-text')).toHaveText('2 invoices are more than 60 days overdue and there is no reply on file.');
  await expect(detail.locator('tbody tr')).toHaveCount(2);
  await expect(detail.locator('tbody')).toContainText('16 September 2026');
  await expect(detail.locator('.mail-value').first()).toHaveText('Sunita Ghosh <ap@meghna-pharma.example>');
  await expect(page.getByLabel('Subject')).toHaveValue('Overdue invoices DEMO-INV-5001 and DEMO-INV-5002 (₹3,50,000.00)');
  await expect(page.getByLabel('Message')).toHaveValue(/^Dear Sunita,/);
  await expect(detail.locator('.checks li')).toHaveCount(4);
  await expect(detail.getByText('Written by the agent')).toBeVisible();
  await noHorizontalScroll(page);
  await shot(page, 'review-1920');
  await shot(page, 'review-1920-full', {fullPage: true});
});

test('approving a draft shows Open in Outlook, Open in mail app and Copy text', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  const api = await mockApi(page);
  await open(page, '#review');
  await customerButton(page, 'Meghna Pharma').click();
  await page.getByRole('button', {name: 'Approve', exact: true}).click();
  const outlook = page.getByRole('link', {name: 'Open in Outlook'});
  await expect(outlook).toBeVisible();
  await expect(outlook).toHaveAttribute('href', /^https:\/\/outlook\.office\.com\/mail\/deeplink\/compose\?to=ap%40meghna-pharma\.example&subject=/);
  await expect(outlook).toHaveAttribute('target', '_blank');
  await expect(outlook).toHaveAttribute('rel', /noopener/);
  await expect(page.getByRole('link', {name: 'Open in mail app'})).toHaveAttribute('href', /^mailto:ap@meghna-pharma\.example\?subject=/);
  await expect(page.locator('[data-status="approved"]')).toContainText('Approved by admin at 09:42');
  expect(decisions(api).map((c) => c.body)).toEqual([{action: 'approve'}]);
  await expect(customerButton(page, 'Meghna Pharma')).toContainText('Approved');
  await expect(page.locator('#review-count')).toHaveText('3');

  await page.getByRole('button', {name: 'Copy text'}).click();
  await expect(page.locator('#copy-draft')).toHaveText('Copied');
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  expect(copied).toMatch(/^Subject: Overdue invoices DEMO-INV-5001 and DEMO-INV-5002/);
  expect(copied).toContain('Dear Sunita,');
});

test('rejecting a draft requires a note', async ({page}) => {
  const api = await mockApi(page);
  await open(page, '#review');
  await customerButton(page, 'Coastal Foods').click();
  await expect(page.locator('.quote')).toContainText('We will clear DEMO-INV-7001 by 28 November 2026.');
  await page.getByRole('button', {name: 'Reject', exact: true}).click();
  await page.getByRole('button', {name: 'Confirm reject'}).click();
  await expect(page.getByRole('alert')).toHaveText('Add a note so the account manager knows why the draft was rejected.');
  expect(decisions(api)).toHaveLength(0);

  await page.getByLabel('Reason for rejecting').fill('Fatima called this morning. The payment goes out today.');
  await page.getByRole('button', {name: 'Confirm reject'}).click();
  await expect(page.locator('[data-status="rejected"]')).toContainText('Rejected by admin');
  await expect(page.getByText('Note: Fatima called this morning. The payment goes out today.')).toBeVisible();
  expect(decisions(api).map((c) => c.body)).toEqual([{action: 'reject', note: 'Fatima called this morning. The payment goes out today.'}]);
  await expect(customerButton(page, 'Coastal Foods')).toContainText('Rejected');
});

test('an edit that fails the checks shows the reason inline, and a clean edit saves', async ({page}) => {
  const api = await mockApi(page);
  await open(page, '#review');
  await customerButton(page, 'Zenith Software').click();
  const message = page.getByLabel('Message');
  const original = await message.inputValue();
  await expect(page.getByRole('button', {name: 'Save edits'})).toBeDisabled();
  await message.fill(original.replace('Best regards,', 'If you pay this week we can offer a 5% discount.\n\nBest regards,'));
  await page.getByRole('button', {name: 'Save edits'}).click();
  await expect(page.locator('#draft-error')).toHaveText('The draft failed its checks: it mentions "discount", which drafts may not offer.');
  await expect(page.getByLabel('Message')).toHaveValue(/5% discount/);

  await page.getByLabel('Message').fill(original.replace('Best regards,', 'Kind regards,'));
  await page.getByRole('button', {name: 'Save edits'}).click();
  await expect(page.locator('#draft-error')).toHaveCount(0);
  await expect(page.locator('.draft-badges')).toContainText('Edited');
  await expect(page.getByLabel('Message')).toHaveValue(/Kind regards,/);
  expect(decisions(api).map((c) => c.body.action)).toEqual(['edit', 'edit']);
  expect(decisions(api)[1].body.subject).toBe('Copy of invoice DEMO-INV-8001 with PO reference');
});

test('cash application approval unlocks the NetSuite import CSV', async ({page}) => {
  const api = await mockApi(page);
  await open(page, '#review');
  await expect(page.getByRole('link', {name: 'Download NetSuite import (CSV)'})).toHaveCount(0);
  await page.getByRole('button', {name: 'Approve cash application'}).click();
  const csv = page.getByRole('link', {name: 'Download NetSuite import (CSV)'});
  await expect(csv).toBeVisible();
  await expect(csv).toHaveAttribute('href', '/api/v1/collect/runs/COLLECT-4b8e0c2d9f61/netsuite-import.csv');
  await expect(page.getByRole('button', {name: 'Approve cash application'})).toHaveCount(0);
  await expect(page.locator('.proposal[data-state="approved"]')).toHaveCount(2);
  await expect(page.locator('.cash-summary')).toHaveText('2 payments approved and ready for NetSuite.');
  expect(api.calls.find((c) => c.path.endsWith('/cash/approve')).body).toEqual({});
  const [download] = await Promise.all([page.waitForEvent('download'), csv.click()]);
  expect(download.suggestedFilename()).toBe('netsuite-import-COLLECT-4b8e0c2d9f61.csv');
  expect(api.calls.filter((c) => c.method === 'GET' && c.path.endsWith('/netsuite-import.csv'))).toHaveLength(1);
  expect(fs.readFileSync(await download.path(), 'utf8')).toContain('DEMO-BANK-2,Orion Technologies,DEMO-INV-2001,98000.00,2000.00');

  // A refused export explains itself instead of saving an error page as a CSV.
  api.failures['GET /collect/runs/COLLECT-4b8e0c2d9f61/netsuite-import.csv'] = {status: 409, detail: 'Nothing is approved for export yet.', times: 1};
  await csv.click();
  await expect(page.getByRole('alert')).toHaveText('Nothing is approved for export yet.');
});

test('only controllers see the cash approval button', async ({page}) => {
  await mockApi(page, {user: {id: 'collections', name: 'Collections Desk', role: 'collections'}});
  await open(page, '#review');
  await expect(page.locator('#view-review')).toHaveAttribute('data-state', 'ready');
  await expect(page.getByRole('button', {name: 'Approve cash application'})).toHaveCount(0);
  await expect(page.getByText('A controller approves the cash application.')).toBeVisible();
  await expect(page.getByRole('button', {name: 'Approve', exact: true})).toBeVisible();
});

test('Ask why answers as plain text in a side panel', async ({page}) => {
  const api = await mockApi(page);
  await open(page, '#review');
  await customerButton(page, 'Meghna Pharma').click();
  await page.getByRole('button', {name: 'Ask why'}).click();
  const panel = page.getByRole('dialog', {name: 'Ask why'});
  await expect(panel).toBeVisible();
  await expect(panel.locator('#ask-answer-text')).toContainText('Meghna Pharma is on Escalate because');
  const ask = api.calls.find((c) => c.path === '/collect/ask');
  expect(ask.body.customer_id).toBe('DEMO-C05');
  expect(ask.body.question.length).toBeGreaterThanOrEqual(2);
  expect(ask.body.question.length).toBeLessThanOrEqual(500);
  const answer = await panel.locator('#ask-answer-text').evaluate((el) => ({text: el.innerText, whiteSpace: getComputedStyle(el).whiteSpace, children: el.children.length}));
  expect(answer.whiteSpace).toBe('pre-wrap');
  expect(answer.children).toBe(0);
  expect(answer.text).toContain('\n• DEMO-INV-5001');
  await shot(page, 'review-ask-1920');
  await page.keyboard.press('Escape');
  await expect(panel).toHaveCount(0);
});

test('email intake accepts pasted text and uploads an email into the next run', async ({page}) => {
  const api = await mockApi(page);
  await open(page, '#today');
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'after');

  const openImport = () => page.getByRole('button', {name: 'Import email', exact: true}).click();
  await openImport();
  const dialog = page.getByRole('dialog', {name: 'Import customer email'});
  await expect(dialog).toBeVisible();
  await dialog.getByLabel('From', {exact: true}).fill('help@zenith.example');
  await dialog.getByLabel('Subject', {exact: true}).fill('Invoice dispute');
  await dialog.getByLabel('Message', {exact: true}).fill('We dispute DEMO-INV-8001.');
  await dialog.getByRole('button', {name: 'Import', exact: true}).click();
  await expect(page.locator('.extra-chip')).toHaveText(['Invoice dispute']);
  expect(api.calls.some((c) => c.path === '/collect/run')).toBe(false);
  await page.reload();
  await expect(page.locator('.extra-chip')).toHaveCount(0);

  await openImport();
  await dialog.getByLabel('Email file', {exact: true}).setInputFiles({
    name: 'receipt.eml', mimeType: 'message/rfc822', buffer: Buffer.from('From: ar@indus-logistics.example'),
  });
  await expect(dialog.getByLabel('From', {exact: true})).toHaveValue('ar@indus-logistics.example');
  await expect(dialog.getByLabel('Subject', {exact: true})).toHaveValue('Payment for DEMO-INV-6001');
  await expect(dialog.getByLabel('Message', {exact: true})).toHaveValue('We paid DEMO-INV-6001 yesterday.');
  await dialog.getByRole('button', {name: 'Import and run'}).click();
  await expect.poll(() => api.calls.filter((c) => c.path === '/collect/run').length).toBe(1);
  expect(api.calls.find((c) => c.path === '/collect/run').body).toEqual({
    reset_demo: true,
    imported_messages: [{
      sender_email: 'ar@indus-logistics.example', subject: 'Payment for DEMO-INV-6001',
      body: 'We paid DEMO-INV-6001 yesterday.', internet_message_id: '<payment-6001@indus-logistics.example>',
      sent_at: '2026-11-29T12:00:00Z',
    }],
  });
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'after', {timeout: 20000});
  await expect(tile(page, 'chases_stopped').locator('.tile-value')).toHaveText('7');
  await reviewTab(page).click();
  await customerButton(page, 'Indus Logistics').click();
  await expect(page.locator('#customer-detail .detail-name-row .chip')).toHaveText('Verify payment claim');
});

test('a posted Teams brief shows the time it was posted', async ({page}) => {
  await mockApi(page, {teamsPosted: true});
  await open(page);
  await expect(page.locator('[data-teams="posted"]')).toHaveText('Posted to Teams ✓ 09:01');
});

test('Cost and trust shows the run cost, prices, value and guardrails', async ({page}) => {
  await mockApi(page);
  await open(page, '#costs');
  await expect(page.locator('#view-costs')).toHaveAttribute('data-state', 'ready');
  await expect(page.locator('[data-stat="latest"] .stat-value')).toHaveText('$0.096');
  await expect(page.locator('[data-stat="latest"]')).toContainText('4 model calls · 46,200 tokens (20,000 cached) · 47 s');
  await expect(page.locator('[data-stat="month"] .stat-value')).toHaveText('$0.871');
  await expect(page.locator('[data-stat="projection"] .stat-value')).toHaveText('$9.89');
  await expect(page.locator('[data-stat="projection"]')).toContainText('AI $2.11 + hosting $7.78 · 22 mornings');
  await expect(page.locator('.price-value')).toHaveText(['$2.00', '$0.10', '$10.00']);
  await expect(page.getByText('Source: Azure Retail Prices API, effective 2026-11-01')).toBeVisible();
  await expect(page.locator('.guardrails li')).toHaveCount(7);
  await expect(page.getByRole('cell', {name: 'Nova AI0125: 52–80 payments in up to 4 h a week'})).toBeVisible();
  await expect(page.getByRole('cell', {name: 'Morning run completed'})).toBeVisible();
  await expect(page.getByRole('cell', {name: 'Mon 30 Nov, 09:01'}).first()).toBeVisible();
  await expect(page.locator('#runs-title').locator('xpath=ancestor::section[1]').locator('tbody tr')).toHaveCount(5);
  await noHorizontalScroll(page);
  await shot(page, 'costs-1920');
  await shot(page, 'costs-1920-full', {fullPage: true});
});

test('fits 1366×768 without horizontal scrolling, tiles in one row', async ({page}) => {
  await page.setViewportSize({width: 1366, height: 768});
  await mockApi(page);
  await open(page, '#today');
  await expect(page.locator('[data-tile]')).toHaveCount(4);
  await tilesInOneRow(page);
  await noHorizontalScroll(page);
  await shot(page, 'today-1366');

  await reviewTab(page).click();
  await expect(page.locator('#view-review')).toHaveAttribute('data-state', 'ready');
  await expect(customerButton(page, 'Meghna Pharma')).toHaveAttribute('aria-pressed', 'true');
  await noHorizontalScroll(page);
  await shot(page, 'review-1366');

  await page.getByRole('link', {name: 'Cost and trust'}).click();
  await expect(page.locator('#view-costs')).toHaveAttribute('data-state', 'ready');
  await noHorizontalScroll(page);
  await shot(page, 'costs-1366');

  await page.getByRole('link', {name: 'Today'}).click();
  await page.getByRole('button', {name: 'Add a customer email'}).click();
  await expect(page.getByRole('dialog', {name: 'Add a customer email'})).toBeVisible();
  await noHorizontalScroll(page);
  await page.keyboard.press('Escape');

  await page.setViewportSize({width: 1200, height: 800});
  await tilesInOneRow(page);
  await noHorizontalScroll(page);
});

test('no console errors across every screen', async ({page}) => {
  await mockApi(page);
  await open(page, '#today');
  await expect(page.locator('#view-today')).toHaveAttribute('data-state', 'after');
  await reviewTab(page).click();
  await expect(page.locator('#view-review')).toHaveAttribute('data-state', 'ready');
  for (const name of ['Coastal Foods', 'Apex Retail', 'Sunrise Retail', 'Nimbus Cloud']) await customerButton(page, name).click();
  await page.getByRole('link', {name: 'Cost and trust'}).click();
  await expect(page.locator('#view-costs')).toHaveAttribute('data-state', 'ready');
  await page.getByRole('link', {name: 'Today'}).click();
  await expect(page.locator('.teams-frame')).toBeVisible();
  expect(problems).toEqual([]);
});
