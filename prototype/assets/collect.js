/* FinPilot Collect: Today, Review and Cost and trust.
 * Vanilla JS with no build step. CSP-safe: no inline handlers, no eval, and API text is
 * inserted with textContent only (the h() helper never parses HTML). */
(() => {
  'use strict';

  /* ---------- Constants ---------- */
  const API_BASE = '/api/v1';
  const POLL_MS = 1000;
  const MAX_EXTRAS = 5;
  const BODY_MAX = 10000;
  const EMAIL_FILE_MAX = 1024 * 1024;
  const QUESTION_MIN = 2;
  const QUESTION_MAX = 500;
  const ROUTES = ['today', 'review', 'costs'];
  const ROUTE_TITLES = {today: 'Today', review: 'Review', costs: 'Cost and trust'};
  const OPERATOR_ROLES = new Set(['admin', 'controller', 'collections']);
  const CONTROLLER_ROLES = new Set(['admin', 'controller']);
  const ROLE_LABELS = {admin: 'Administrator', controller: 'Controller', collections: 'Collections', sales_am: 'Account manager', view: 'Read only'};

  const STEP_INFO = {
    escalate: {label: 'Escalate', severity: 'high', icon: 'triangle-alert'},
    firm_reminder: {label: 'Firm reminder', severity: 'high', icon: 'mail-warning'},
    friendly_reminder: {label: 'Friendly reminder', severity: 'medium', icon: 'mail'},
    reply_with_copy: {label: 'Send invoice copy', severity: 'medium', icon: 'files'},
    verify_claim: {label: 'Verify payment claim', severity: 'attention', icon: 'search-check'},
    pause: {label: 'Paused: dispute', severity: 'attention', icon: 'circle-pause'},
    wait: {label: 'Waiting for promised payment', severity: 'info', icon: 'calendar-clock'},
    no_chase: {label: 'No chase: paid', severity: 'good', icon: 'circle-check-big'},
    not_due: {label: 'Not due yet', severity: 'neutral', icon: 'clock'},
  };
  const SEVERITIES = new Set(['high', 'medium', 'attention', 'info', 'good', 'neutral']);
  const STOPPED_STEPS = new Set(['no_chase', 'pause', 'verify_claim', 'wait']);
  const NEXT_STEP_NOTES = {
    no_chase: 'No reminder goes out. The payment waits for the controller to approve the cash application.',
    pause: 'No reminder goes out while the account manager reviews the dispute.',
    verify_claim: 'No reminder goes out until the account manager checks the claim against the bank.',
    wait: 'No reminder goes out before the promised date.',
    not_due: 'Nothing to do until the invoice falls due.',
  };
  const SIGNAL_LABELS = {
    payment_advice: 'Payment advice', payment_claim: 'Says it has paid', promise_to_pay: 'Promise to pay',
    dispute: 'Dispute', invoice_copy_request: 'Invoice copy request', suspicious: 'Suspicious', other: 'Other',
  };
  const NEEDS_KIND = {
    suspense: {label: 'Unidentified receipt', icon: 'banknote', tone: 'info'},
    suspicious: {label: 'Suspicious email', icon: 'shield-alert', tone: 'high'},
    dispute: {label: 'Dispute', icon: 'message-square-warning', tone: 'attention'},
    verify_claim: {label: 'Payment claim to verify', icon: 'search-check', tone: 'attention'},
  };
  const PROPOSAL_STATE = {
    pending: {label: 'Ready to approve', tone: 'info'},
    approved: {label: 'Approved', tone: 'good'},
    rejected: {label: 'Rejected', tone: 'neutral'},
    suspense: {label: 'Suspense', tone: 'attention'},
    dispute: {label: 'On hold: dispute', tone: 'attention'},
  };
  const EVENT_LABELS = {
    'session.login': 'Signed in', 'session.logout': 'Signed out',
    'collect.run.started': 'Morning run started', 'collect.run.completed': 'Morning run completed', 'collect.run.failed': 'Morning run failed',
    'collect.draft.approved': 'Draft approved', 'collect.draft.edited': 'Draft edited', 'collect.draft.rejected': 'Draft rejected',
    'collect.cash.approved': 'Cash application approved', 'collect.netsuite.exported': 'NetSuite import downloaded', 'collect.netsuite.posted': 'Posted to NetSuite',
    'collect.ask': 'Question answered', 'collect.email.flagged': 'Suspicious email flagged',
    'teams.posted': 'Posted to Teams', 'teams.failed': 'Teams post failed', 'demo.reset': 'Sample data refreshed',
    'administrator.initialized': 'Administrator created',
  };
  const AGENT_STEPS = [
    {icon: 'inbox', title: 'Read', text: 'Open invoices, overnight bank credits and the customer mailbox.'},
    {icon: 'banknote', title: 'Apply cash', text: 'Split payments, TDS short-payments, disputes and unidentified receipts.'},
    {icon: 'mail-search', title: 'Read the emails', text: 'Payment advice, promises, disputes, copy requests and suspicious mail.'},
    {icon: 'route', title: 'Decide the next step', text: 'Fixed rules for every invoice: stop, wait, verify, remind or escalate.'},
    {icon: 'pen-line', title: 'Draft for approval', text: 'One follow-up per customer, in the account manager’s name, checked before you see it.'},
  ];
  const TRUST_POINTS = [
    {icon: 'shield-check', text: 'The model cannot send, post or change records'},
    {icon: 'calculator', text: 'Python computes every amount'},
    {icon: 'user-round-check', text: 'People approve every email and cash application'},
  ];
  const STATUS_MESSAGES = {
    400: 'The request was not accepted.', 401: 'Sign in to continue.', 403: 'Your role does not allow this action.',
    404: 'That item was not found.', 409: 'This changed in the meantime. Refresh and try again.', 413: 'The request is too large.',
    422: 'Some details need fixing.', 429: 'Too many requests. Wait a moment and try again.',
    500: 'The server hit a problem. Try again in a moment.', 502: 'The server is restarting. Try again in a moment.',
    503: 'The service is busy or starting. Try again in a moment.', 504: 'The server took too long to answer. Try again.',
  };

  /* ---------- State ---------- */
  const state = {
    user: null,
    overview: null,
    run: null,
    loading: false,
    loadError: '',
    runError: '',
    job: null,
    jobId: '',
    lastJob: null,
    jobSeenAt: 0,
    elapsedShown: 0,
    pollTimer: 0,
    pollSeq: 0,
    pollFailures: 0,
    tickTimer: 0,
    starting: false,
    runNotice: '',
    timeline: null,
    animateTiles: false,
    costs: null,
    costsError: '',
    costsLoading: false,
    connections: null,
    connectionResults: {},
    filter: 'all',
    selectedId: '',
    edits: {},
    draftErrors: {},
    rejecting: '',
    rejectNote: '',
    busy: new Set(),
    cashError: '',
    extras: [],
    lastRoute: '',
  };

  /* ---------- DOM helpers ---------- */
  const $ = (selector, root = document) => root.querySelector(selector);

  function append(el, children) {
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false || child === '') continue;
      el.append(child instanceof Node ? child : String(child));
    }
    return el;
  }

  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === 'class') el.className = value;
        else if (key === 'text') el.textContent = value;
        else if (key === 'dataset') {
          for (const [k, v] of Object.entries(value)) if (v !== null && v !== undefined) el.dataset[k] = String(v);
        } else if (key === 'style') Object.assign(el.style, value);
        else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2).toLowerCase(), value);
        else if (key === 'value') el.value = value;
        else if (value === true) el.setAttribute(key, '');
        else el.setAttribute(key, String(value));
      }
    }
    return append(el, children);
  }

  function fill(el, ...children) {
    el.replaceChildren();
    return append(el, children);
  }

  function icon(name, extraClass) {
    const lib = window.lucide;
    const pascal = String(name).replace(/(^|-)([a-z0-9])/g, (_, __, c) => c.toUpperCase());
    const node = lib && lib.icons && lib.icons[pascal];
    if (!node || typeof lib.createElement !== 'function') {
      return h('span', {class: 'icon' + (extraClass ? ' ' + extraClass : ''), 'aria-hidden': 'true'});
    }
    const svg = lib.createElement(node);
    svg.setAttribute('class', `icon lucide lucide-${name}` + (extraClass ? ' ' + extraClass : ''));
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    return svg;
  }

  function scanIcons() {
    if (window.lucide && typeof window.lucide.createIcons === 'function') window.lucide.createIcons();
  }

  const reducedMotion = () => window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const enc = encodeURIComponent;

  /* ---------- Formatting ---------- */
  const intFmt = new Intl.NumberFormat('en-US');
  const inrFmt = new Intl.NumberFormat('en-IN', {style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2});

  function toNumber(value) {
    const n = typeof value === 'number' ? value : Number(String(value ?? '').replace(/,/g, ''));
    return Number.isFinite(n) ? n : null;
  }
  function fmtInt(value) {
    const n = toNumber(value);
    return n === null ? '–' : intFmt.format(Math.round(n));
  }
  function fmtUsd(value) {
    const n = toNumber(value);
    if (n === null) return '–';
    if (n === 0) return '$0.00';
    if (Math.abs(n) >= 1) return '$' + n.toFixed(2);
    if (Math.abs(n) < 0.0001) return '<$0.0001';
    let text = n.toFixed(4).replace(/0+$/, '');
    if ((text.split('.')[1] || '').length < 2) text = n.toFixed(2);
    return '$' + text;
  }
  function plural(count, word, many) {
    return toNumber(count) === 1 ? word : (many || word + 's');
  }
  function fmtDuration(seconds) {
    const total = Math.max(0, Math.round(toNumber(seconds) || 0));
    if (total < 60) return `${total} s`;
    const minutes = Math.floor(total / 60);
    const rest = total % 60;
    return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
  }
  function fmtClock(seconds) {
    const total = Math.max(0, Math.floor(toNumber(seconds) || 0));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
  }
  function parseDate(value) {
    if (!value) return null;
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }
  function fmtTime(value) {
    const date = parseDate(value);
    return date ? date.toLocaleTimeString('en-GB', {hour: '2-digit', minute: '2-digit', hour12: false}) : '';
  }
  function fmtDayTime(value) {
    const date = parseDate(value);
    if (!date) return '';
    return `${date.toLocaleDateString('en-GB', {weekday: 'short', day: 'numeric', month: 'short'})}, ${fmtTime(value)}`;
  }
  function fmtDate(isoDate) {
    if (!isoDate) return '';
    const date = parseDate(/^\d{4}-\d{2}-\d{2}$/.test(isoDate) ? isoDate + 'T00:00:00Z' : isoDate);
    return date ? date.toLocaleDateString('en-GB', {day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC'}) : String(isoDate);
  }
  function moneyParts(display) {
    const text = String(display ?? '');
    const dot = text.lastIndexOf('.');
    return dot > 0 && /^\.\d{2}$/.test(text.slice(dot)) ? [text.slice(0, dot), text.slice(dot)] : [text, ''];
  }
  function setMoney(el, display) {
    const [main, dec] = moneyParts(display);
    fill(el, h('span', {class: 'int'}, main || '–'), dec ? h('span', {class: 'dec'}, dec) : null);
  }
  function modelName(model) {
    return String(model || '').replace(/^gpt-/i, 'GPT-').replace(/-([a-z])/g, (_, c) => ' ' + c.toUpperCase());
  }
  function initials(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    return ((parts[0] || '?')[0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase();
  }
  function stepInfo(customerOrInvoice) {
    const known = STEP_INFO[customerOrInvoice.step] || {};
    const severity = SEVERITIES.has(customerOrInvoice.severity) ? customerOrInvoice.severity : (known.severity || 'neutral');
    return {label: customerOrInvoice.step_label || known.label || humanize(customerOrInvoice.step || 'Next step'), severity, icon: known.icon || 'circle-dot'};
  }
  function humanize(text) {
    const words = String(text || '').replace(/[._]+/g, ' ').trim();
    return words ? words[0].toUpperCase() + words.slice(1) : '';
  }
  function stepChip(item, extraClass) {
    const info = stepInfo(item);
    return h('span', {class: `chip sev-${info.severity}` + (extraClass ? ' ' + extraClass : '')}, info.label);
  }

  /* ---------- API ---------- */
  class ApiError extends Error {
    constructor(status, message, detail) {
      super(message);
      this.name = 'ApiError';
      this.status = status;
      this.detail = detail;
    }
  }

  function detailText(detail) {
    if (detail === null || detail === undefined) return '';
    if (typeof detail === 'string') return detail.trim();
    if (Array.isArray(detail)) {
      return detail.map((item) => {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object') {
          const field = Array.isArray(item.loc) ? item.loc.filter((part) => !['body', 'query', 'path'].includes(part)).join(' ') : '';
          const message = item.msg || item.message || '';
          return field && message ? `${humanize(field)}: ${message}` : (message || humanize(field));
        }
        return String(item);
      }).filter(Boolean).join(' ');
    }
    if (typeof detail === 'object') {
      if (Array.isArray(detail.errors)) return detailText(detail.errors);
      return detailText(detail.message || detail.msg || detail.error || '');
    }
    return String(detail);
  }

  async function api(path, {method, body, handle401 = true} = {}) {
    const init = {method: method || (body === undefined ? 'GET' : 'POST'), credentials: 'same-origin', headers: {Accept: 'application/json'}};
    if (body !== undefined) {
      if (body instanceof FormData) init.body = body;
      else {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(body);
      }
    }
    let response;
    try {
      response = await fetch(API_BASE + path, init);
    } catch {
      throw new ApiError(0, 'Could not reach the server. Check the connection and try again.');
    }
    const text = await response.text().catch(() => '');
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch { data = null; }
    }
    if (!response.ok) {
      const message = detailText(data && data.detail) || STATUS_MESSAGES[response.status] || `The server answered with an error (${response.status}).`;
      if (response.status === 401 && handle401) onSessionLost(message);
      throw new ApiError(response.status, message, data && data.detail);
    }
    if (text && data === null) throw new ApiError(response.status, 'The server sent an unexpected answer. Try again in a moment.');
    return data;
  }

  /* ---------- Roles ---------- */
  const role = () => (state.user && state.user.role) || '';
  const canOperate = () => OPERATOR_ROLES.has(role());
  const isController = () => CONTROLLER_ROLES.has(role());
  const canDecide = () => canOperate() || role() === 'sales_am';

  /* ---------- Email intake ---------- */
  function removeExtra(id) {
    state.extras = state.extras.filter((message) => message.id !== id);
    render();
    toast('Email removed from the run.');
  }

  /* ---------- Toasts ---------- */
  function toast(message, tone) {
    const host = $('#toasts');
    if (!host) return;
    const el = h('div', {class: 'toast' + (tone ? ' ' + tone : ''), role: 'status'},
      icon(tone === 'bad' ? 'circle-alert' : tone === 'good' ? 'circle-check' : 'info'), h('span', null, message));
    host.append(el);
    setTimeout(() => {
      el.classList.add('is-leaving');
      setTimeout(() => el.remove(), 300);
    }, 3600);
  }

  /* ---------- Session ---------- */
  function setAppView(view) {
    $('#collect-app').dataset.view = view;
    $('#boot').hidden = view !== 'boot';
    $('#login-screen').hidden = view !== 'login';
    $('#shell').hidden = view !== 'app';
  }

  function resetSession() {
    stopPolling();
    stopTicker();
    closeOverlays();
    Object.assign(state, {
      user: null, overview: null, run: null, loading: false, loadError: '', runError: '', job: null, jobId: '', lastJob: null,
      starting: false, runNotice: '', timeline: null, costs: null, costsError: '', costsLoading: false, filter: 'all',
      selectedId: '', edits: {}, draftErrors: {}, rejecting: '', rejectNote: '', cashError: '', lastRoute: '',
      connections: null, connectionResults: {}, extras: [],
    });
    state.busy.clear();
  }

  function showLogin(message) {
    resetSession();
    setAppView('login');
    const error = $('#login-error');
    error.textContent = message || '';
    error.hidden = !message;
    const submit = $('#login-submit');
    submit.disabled = false;
    submit.textContent = 'Sign in';
    requestAnimationFrame(() => {
      const user = $('#login-username');
      (user.value ? $('#login-password') : user).focus();
    });
  }

  function onSessionLost(message) {
    if (!state.user) return;
    showLogin(message && !/^sign in required/i.test(message) ? message : 'Your session has ended. Sign in again.');
  }

  async function onLoginSubmit(event) {
    event.preventDefault();
    const username = $('#login-username').value.trim();
    const password = $('#login-password').value;
    const error = $('#login-error');
    if (!username || !password) {
      error.textContent = 'Enter your username and password.';
      error.hidden = false;
      return;
    }
    const submit = $('#login-submit');
    submit.disabled = true;
    submit.textContent = 'Signing in…';
    error.hidden = true;
    try {
      await api('/auth/login', {body: {username, password}, handle401: false});
      $('#login-password').value = '';
      const user = await api('/auth/me', {handle401: false});
      await enterApp(user);
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
      $('#login-password').select();
    } finally {
      submit.disabled = false;
      submit.textContent = 'Sign in';
    }
  }

  async function signOut() {
    const button = $('#sign-out');
    button.disabled = true;
    try {
      await api('/auth/logout', {body: {}, handle401: false});
    } catch { /* the session is cleared locally either way */ }
    button.disabled = false;
    showLogin('');
    toast('Signed out.');
  }

  async function enterApp(user) {
    resetSession();
    state.user = user || {};
    setAppView('app');
    renderUser();
    render();
    await loadCore();
  }

  function renderUser() {
    const user = state.user || {};
    const name = user.name || user.id || 'Signed in';
    $('#user-avatar').textContent = initials(name);
    $('#user-name').textContent = name;
    const roleLabel = ROLE_LABELS[user.role] || humanize(user.role || '');
    // "Workspace Administrator · Administrator" says the same thing twice.
    $('#user-role').textContent = roleLabel && !name.toLowerCase().includes(roleLabel.toLowerCase()) ? roleLabel : '';
    $('#user-role').hidden = !$('#user-role').textContent;
    $('#user-badge').title = `${name}${user.email ? ' · ' + user.email : ''}`;
  }

  function normaliseRun(run) {
    if (!run || typeof run !== 'object') return null;
    run.tiles = run.tiles || {};
    run.receipt = run.receipt || {};
    run.customers = Array.isArray(run.customers) ? run.customers : [];
    run.needs_person = Array.isArray(run.needs_person) ? run.needs_person : [];
    run.cash_application = run.cash_application || {};
    run.cash_application.proposals = Array.isArray(run.cash_application.proposals) ? run.cash_application.proposals : [];
    run.cash_application.approvable_ids = Array.isArray(run.cash_application.approvable_ids) ? run.cash_application.approvable_ids : [];
    run.teams = run.teams || {};
    for (const customer of run.customers) {
      customer.invoices = Array.isArray(customer.invoices) ? customer.invoices : [];
      customer.evidence = Array.isArray(customer.evidence) ? customer.evidence : [];
    }
    return run;
  }

  async function loadCore() {
    state.loading = true;
    state.loadError = '';
    state.runError = '';
    render();
    const [overview, run, connections] = await Promise.allSettled([
      api('/collect/overview'),
      api('/collect/runs/latest'),
      canOperate() ? api('/collect/connections') : Promise.resolve(null),
    ]);
    if (!state.user) return;
    state.loading = false;
    if (overview.status === 'fulfilled') state.overview = overview.value || {};
    else if (overview.reason.status === 401) return;
    else state.loadError = overview.reason.message;
    if (run.status === 'fulfilled') state.run = normaliseRun(run.value);
    else if (run.reason.status === 404) state.run = null;
    else if (run.reason.status === 401) return;
    else state.runError = `The latest run could not be loaded. ${run.reason.message}`;
    state.connections = connections.status === 'fulfilled' ? connections.value : null;
    render();
    const active = state.overview && state.overview.active_job;
    if (active && !(state.job && isActive(state.job))) resumeJob(active);
  }

  /* ---------- Routing ---------- */
  function currentRoute() {
    const route = (location.hash || '').replace(/^#\/?/, '').split(/[/?]/)[0];
    return ROUTES.includes(route) ? route : 'today';
  }

  function navigate(route) {
    if (currentRoute() === route && location.hash === '#' + route) render();
    else location.hash = route;
  }

  function onHashChange() {
    if (!state.user) return;
    closeOverlays();
    render();
  }

  function render() {
    if (!state.user) return;
    const route = currentRoute();
    for (const tab of document.querySelectorAll('.tab')) {
      const active = tab.dataset.route === route;
      tab.classList.toggle('is-active', active);
      if (active) tab.setAttribute('aria-current', 'page');
      else tab.removeAttribute('aria-current');
    }
    for (const name of ROUTES) $('#view-' + name).hidden = name !== route;
    renderReviewCount();
    if (route === 'today') renderToday();
    else if (route === 'review') renderReview();
    else renderCosts();
    document.title = `${ROUTE_TITLES[route]} · FinPilot Collect`;
    if (state.lastRoute && state.lastRoute !== route) window.scrollTo(0, 0);
    state.lastRoute = route;
  }

  function draftCounts(run) {
    const counts = {proposed: 0, approved: 0, rejected: 0, total: 0};
    for (const customer of (run && run.customers) || []) {
      const draft = customer.draft;
      if (!draft) continue;
      counts.total += 1;
      if (counts[draft.state] !== undefined) counts[draft.state] += 1;
    }
    return counts;
  }

  function renderReviewCount() {
    const badge = $('#review-count');
    const proposed = state.run ? draftCounts(state.run).proposed : 0;
    badge.textContent = proposed ? String(proposed) : '';
    badge.hidden = !proposed;
    badge.setAttribute('aria-label', proposed ? `${proposed} waiting for approval` : '');
  }

  /* ---------- Shared blocks ---------- */
  function loadingCard(text) {
    return h('div', {class: 'card placeholder', role: 'status'}, h('span', {class: 'spinner', 'aria-hidden': 'true'}), h('p', null, text));
  }

  function errorCard(message, retry) {
    return h('div', {class: 'card error-card', role: 'alert'},
      h('span', {class: 'failure-icon'}, icon('circle-alert')),
      h('div', {class: 'stack', style: {gap: '14px'}},
        h('div', null, h('h2', {class: 'card-title'}, 'Something went wrong'), h('p', null, message)),
        retry ? h('div', {class: 'action-row'}, h('button', {class: 'btn btn-secondary', type: 'button', onclick: retry}, icon('rotate-ccw'), 'Try again')) : null));
  }

  function inlineAlert(message) {
    return h('p', {class: 'inline-alert', role: 'alert'}, icon('circle-alert'), h('span', null, message));
  }

  /* ---------- Today ---------- */
  const isActive = (job) => Boolean(job) && (!job.state || job.state === 'queued' || job.state === 'running');

  function todayMode() {
    if (state.loading && !state.overview) return 'loading';
    if (state.loadError) return 'error';
    if (state.job && isActive(state.job)) return 'running';
    if (state.job && state.job.state === 'failed') return 'failed';
    if (state.run) return 'after';
    return 'before';
  }

  function renderToday() {
    const view = $('#view-today');
    const mode = todayMode();
    view.dataset.state = mode;
    if (state.jobId) view.dataset.jobId = state.jobId;
    else delete view.dataset.jobId;
    if (state.run && state.run.run_id) view.dataset.runId = state.run.run_id;
    else delete view.dataset.runId;
    state.timeline = null;
    let body;
    if (mode === 'loading') body = loadingCard('Loading this morning’s data…');
    else if (mode === 'error') body = errorCard(state.loadError, loadCore);
    else if (mode === 'running') body = runningSection(state.job);
    else if (mode === 'failed') body = failedSection(state.job);
    else if (mode === 'after') body = resultsSection(state.run);
    else body = beforeSection();
    fill(view,
      todayHeader(mode),
      connectionCard(),
      extrasBar(),
      state.runError && mode !== 'error' ? h('div', {style: {marginBottom: '24px'}}, errorCard(state.runError, loadCore)) : null,
      body);
  }

  function connectionCard() {
    const config = state.connections;
    if (!config || (config.morning_source !== 'creatio' && !config.netsuite_read_enabled)) return null;
    const sources = [
      {id: 'creatio', label: 'Creatio CRM mock · Azure SQL', enabled: config.morning_source === 'creatio',
        inactive: 'Morning Collections is using bundled sample data.'},
      {id: 'netsuite', label: 'Oracle NetSuite · live read', enabled: config.netsuite_read_enabled,
        inactive: 'The NetSuite read is disabled.'},
    ];
    return h('section', {class: 'card connections-card', 'aria-labelledby': 'connections-title'},
      h('h2', {id: 'connections-title', class: 'card-title'}, 'Data connections'),
      sources.map((source) => {
        const result = state.connectionResults[source.id];
        const checking = state.busy.has(source.id);
        return h('div', {class: 'connections-row'},
          h('div', null,
            h('strong', null, source.label),
            h('p', {role: 'status', class: result?.error ? 'form-error' : 'card-sub'},
              checking ? 'Checking connection…' : result?.message || (source.enabled
                ? (source.id === 'creatio' ? 'Supplies the synthetic morning feed.' : 'Reads an invoice sample independently of the morning feed.')
                : source.inactive))),
          source.enabled ? h('button', {class: 'btn btn-secondary btn-sm', type: 'button',
            disabled: checking, onclick: () => checkConnection(source.id)},
          source.id === 'creatio' ? 'Check Creatio feed' : 'Read NetSuite sample') : null);
      }));
  }

  async function checkConnection(source) {
    const user = state.user;
    state.busy.add(source);
    renderToday();
    try {
      const result = source === 'creatio'
        ? await api('/collect/data-source')
        : await api('/collect/connections/netsuite', {body: {}});
      if (user !== state.user) return;
      state.connectionResults[source] = source === 'creatio'
        ? {message: result.message, error: !result.healthy}
        : {message: `Read ${result.sample_count} ${plural(result.sample_count, 'invoice')} via ${result.source}.`};
    } catch (error) {
      if (user === state.user && error.status !== 401) {
        state.connectionResults[source] = {message: error.message, error: true};
      }
    } finally {
      if (user === state.user) {
        state.busy.delete(source);
        if (currentRoute() === 'today') renderToday();
      }
    }
  }

  function headlineFor(mode) {
    if (mode === 'loading') return 'Getting this morning ready';
    if (mode === 'error') return 'This morning could not load';
    if (mode === 'running') return 'The agent is working through this morning';
    if (mode === 'failed') return 'The morning run stopped early';
    if (mode === 'before') return 'Clear overnight cash and prepare every follow-up';
    const counts = draftCounts(state.run);
    if (!counts.total) return 'No follow-ups needed this morning';
    if (!counts.proposed) return 'All follow-ups are reviewed';
    return `${counts.proposed} ${plural(counts.proposed, 'follow-up')} ${counts.proposed === 1 ? 'is' : 'are'} ready for approval`;
  }

  function datasetLine() {
    const dataset = (state.overview && state.overview.dataset) || {};
    const parts = [];
    if (state.overview?.data_source === 'creatio') parts.push('Mock Creatio · Azure SQL');
    if (dataset.invoices !== undefined && dataset.invoices !== null) {
      parts.push(`${fmtInt(dataset.invoices)} open ${plural(dataset.invoices, 'invoice')}` + (dataset.open_amount_display ? ` (${dataset.open_amount_display})` : ''));
    }
    if (dataset.bank_credits !== undefined && dataset.bank_credits !== null) parts.push(`${fmtInt(dataset.bank_credits)} bank ${plural(dataset.bank_credits, 'credit')}`);
    if (dataset.emails !== undefined && dataset.emails !== null) parts.push(`${fmtInt(dataset.emails)} customer ${plural(dataset.emails, 'email')}`);
    if (state.extras.length) parts.push(`${state.extras.length} added ${plural(state.extras.length, 'email')}`);
    return parts.length ? h('p', {class: 'dataset', id: 'dataset-line'}, parts.join(' · ')) : null;
  }

  function todayHeader(mode) {
    const overview = state.overview || {};
    const date = overview.today_display || (state.run && state.run.today_display) || '';
    const running = mode === 'running' || state.starting;
    const blocked = !canOperate() || mode === 'loading' || mode === 'error';
    const runButton = h('button', {class: 'btn btn-primary btn-lg' + (running ? ' is-running' : ''), type: 'button', id: 'run-agent', disabled: blocked || running, 'aria-busy': running ? 'true' : null, onclick: () => startRun()},
      running ? h('span', {class: 'spinner spinner-light', 'aria-hidden': 'true'}) : icon('play'),
      running ? 'Running…' : 'Run morning agent');
    const addButton = h('button', {class: 'btn btn-secondary btn-lg', type: 'button', id: 'add-email', disabled: blocked || running, onclick: (event) => openEmailModal(event.currentTarget)},
      icon('mail-plus'), 'Import email');
    return h('header', {class: 'page-head'},
      h('div', {class: 'page-head-text'},
        date ? h('p', {class: 'eyebrow'}, icon('calendar'), date) : null,
        h('h1', {class: 'headline'}, headlineFor(mode)),
        datasetLine()),
      h('div', {class: 'page-head-actions'},
        h('div', {class: 'action-row'}, addButton, runButton),
        !canOperate() && state.user ? h('p', {class: 'hint'}, 'Your role can view results. An operator runs the agent.') : null,
        state.runNotice ? h('p', {class: 'form-error', role: 'alert', id: 'run-notice'}, state.runNotice) : null));
  }

  function extrasBar() {
    if (!state.extras.length) return null;
    return h('div', {class: 'extras', 'aria-label': 'Imported customer emails'},
      h('span', {class: 'extras-label'}, icon('mail-plus'), `Included in each run until removed:`),
      state.extras.map((message) => h('span', {class: 'extra-chip', dataset: {extraId: message.id}},
        h('span', null, message.email.subject || message.email.sender_email),
        h('button', {class: 'extra-chip-remove', type: 'button', 'aria-label': `Remove the email from ${message.customer_name}`, title: 'Remove', onclick: () => removeExtra(message.id)}, icon('x')))));
  }

  function beforeSection() {
    return h('div', {class: 'stack'},
      h('section', {class: 'card strip-card', 'aria-labelledby': 'strip-title'},
        h('div', {class: 'card-head'},
          h('h2', {class: 'card-title', id: 'strip-title'}, 'What the agent does'),
          h('p', {class: 'card-sub'}, 'Every morning, before anyone starts chasing. People approve everything that leaves.')),
        h('ol', {class: 'strip'}, AGENT_STEPS.map((step, index) => h('li', {class: 'strip-step', dataset: {agentStep: index + 1}},
          h('div', {class: 'strip-top'}, h('span', {class: 'strip-icon'}, icon(step.icon)), h('span', {class: 'strip-num', 'aria-hidden': 'true'}, String(index + 1))),
          h('h3', {class: 'strip-title'}, step.title),
          h('p', {class: 'strip-text'}, step.text))))),
      h('ul', {class: 'trust-row'}, TRUST_POINTS.map((point) => h('li', {class: 'trust-point'}, icon(point.icon), h('span', null, point.text)))));
  }

  /* ---------- Live run ---------- */
  function jobSteps(job) {
    return Array.isArray(job && job.steps) ? job.steps.filter((step) => step && typeof step === 'object') : [];
  }

  function stepIcon(step) {
    const kind = step.kind;
    if (kind === 'start') return 'sunrise';
    if (kind === 'warning') return 'shield-alert';
    if (kind === 'error') return 'circle-x';
    if (kind === 'done') return 'flag';
    const title = String(step.title || '').toLowerCase();
    if (/teams|posted/.test(title)) return 'send';
    if (/draft/.test(title)) return 'pen-line';
    if (/plan|next step/.test(title)) return 'route';
    if (/signal|email|mail/.test(title)) return kind === 'check' ? 'mail-check' : 'mail';
    if (/match|cash|payment|bank|credit/.test(title)) return 'banknote';
    if (/invoice|read|inspect/.test(title)) return 'file-text';
    return kind === 'check' ? 'circle-check' : 'sparkles';
  }

  function stepRow(step, index, animate) {
    const kind = ['start', 'tool', 'check', 'warning', 'done', 'error'].includes(step.kind) ? step.kind : 'tool';
    const seconds = toNumber(step.seconds);
    return h('li', {class: `step step-${kind}` + (animate ? ' is-new' : ''), dataset: {stepIndex: index, kind}},
      h('span', {class: 'step-marker'}, icon(stepIcon(step)), h('span', {class: 'spinner', 'aria-hidden': 'true'})),
      h('div', {class: 'step-body'},
        h('p', {class: 'step-title'}, step.title || 'Working'),
        step.detail ? h('p', {class: 'step-detail'}, String(step.detail)) : null),
      seconds === null ? null : h('span', {class: 'step-time'}, `+${fmtDuration(seconds)}`));
  }

  function markCurrent(list, job) {
    const active = isActive(job);
    const rows = list.children;
    for (let i = 0; i < rows.length; i += 1) rows[i].classList.toggle('is-current', active && i === rows.length - 1);
  }

  function statusText(job) {
    if (state.pollFailures >= 2) return 'Reconnecting to the server…';
    if (!job || job.state === 'queued' || !job.state) return 'Starting the agent…';
    if (job.state === 'running') {
      const count = jobSteps(job).length;
      return count ? `Working · ${count} ${plural(count, 'step')} so far` : 'Working…';
    }
    if (job.state === 'complete') return 'Finished';
    return 'Stopped';
  }

  function jobElapsed(job) {
    const base = toNumber(job && job.elapsed_seconds) || 0;
    const value = isActive(job) ? base + Math.max(0, (performance.now() - state.jobSeenAt) / 1000) : base;
    state.elapsedShown = Math.max(state.elapsedShown, value);
    return isActive(job) ? state.elapsedShown : base;
  }

  function counterItem(label, valueEl) {
    return h('div', {class: 'counter'}, h('dt', null, label), h('dd', null, valueEl));
  }

  function runningSection(job) {
    const steps = jobSteps(job);
    const list = h('ol', {class: 'timeline', 'aria-label': 'Agent steps'});
    steps.forEach((step, index) => list.append(stepRow(step, index, false)));
    markCurrent(list, job);
    const empty = steps.length ? null : h('p', {class: 'timeline-empty'}, h('span', {class: 'spinner', 'aria-hidden': 'true'}), 'Starting the agent…');
    const status = h('span', {class: 'run-status', id: 'run-status', role: 'status'}, h('span', {class: 'live-dot', 'aria-hidden': 'true'}), h('span', {class: 'run-status-text'}, statusText(job)));
    const elapsed = h('span', {class: 'elapsed', id: 'run-elapsed', 'aria-label': 'Elapsed time'}, fmtClock(jobElapsed(job)));
    const usage = job.usage || {};
    const calls = h('span', {id: 'counter-calls', dataset: {n: toNumber(usage.calls) || 0}}, fmtInt(usage.calls || 0));
    const tokens = h('span', {id: 'counter-tokens', dataset: {n: toNumber(usage.total_tokens) || 0}}, fmtInt(usage.total_tokens || 0));
    const cost = h('span', {id: 'counter-cost', dataset: {n: toNumber(usage.cost_usd) || 0}}, fmtUsd(usage.cost_usd || 0));
    state.timeline = {list, empty, status, elapsed, calls, tokens, cost};
    startTicker();
    return h('div', {class: 'run-grid'},
      h('section', {class: 'card timeline-card', 'aria-labelledby': 'timeline-title'},
        h('div', {class: 'card-head row'},
          h('div', null, h('h2', {class: 'card-title', id: 'timeline-title'}, icon('activity'), 'Live run'), status),
          h('div', {class: 'elapsed-wrap'}, icon('timer'), elapsed)),
        empty,
        list),
      h('aside', {class: 'card counters-card', 'aria-label': 'Live cost'},
        h('h2', {class: 'card-title'}, icon('gauge'), 'Live cost'),
        h('dl', {class: 'counters'}, counterItem('Model calls', calls), counterItem('Tokens', tokens), counterItem('Cost so far', cost)),
        h('p', {class: 'counters-note'}, icon('shield-check'), h('span', null, 'The model reads and writes text. Python computes every amount, and nothing is sent without a person’s approval.'))));
  }

  function tweenNumber(el, to, format) {
    if (!el) return;
    const from = toNumber(el.dataset.n) || 0;
    const target = toNumber(to) || 0;
    el.dataset.n = String(target);
    if (el._raf) cancelAnimationFrame(el._raf);
    if (reducedMotion() || from === target) {
      el.textContent = format(target);
      return;
    }
    const started = performance.now();
    const frame = (now) => {
      const progress = Math.min(1, (now - started) / 650);
      const eased = 1 - Math.pow(1 - progress, 3);
      el.textContent = format(from + (target - from) * eased);
      if (progress < 1) el._raf = requestAnimationFrame(frame);
    };
    el._raf = requestAnimationFrame(frame);
  }

  function updateTimeline(job) {
    const t = state.timeline;
    if (!t || !t.list.isConnected) {
      if (currentRoute() === 'today') renderToday();
      return;
    }
    const steps = jobSteps(job);
    for (let i = t.list.children.length; i < steps.length; i += 1) t.list.append(stepRow(steps[i], i, true));
    markCurrent(t.list, job);
    if (t.empty && steps.length) {
      t.empty.remove();
      t.empty = null;
    }
    const text = t.status.querySelector('.run-status-text');
    if (text) text.textContent = statusText(job);
    const usage = job.usage || {};
    tweenNumber(t.calls, usage.calls, fmtInt);
    tweenNumber(t.tokens, usage.total_tokens, fmtInt);
    tweenNumber(t.cost, usage.cost_usd, fmtUsd);
  }

  function startTicker() {
    if (state.tickTimer) return;
    state.tickTimer = setInterval(() => {
      if (!state.job || !isActive(state.job)) {
        stopTicker();
        return;
      }
      const t = state.timeline;
      if (t && t.elapsed.isConnected) t.elapsed.textContent = fmtClock(jobElapsed(state.job));
    }, 250);
  }

  function stopTicker() {
    if (state.tickTimer) clearInterval(state.tickTimer);
    state.tickTimer = 0;
  }

  function stopPolling() {
    state.pollSeq += 1;
    if (state.pollTimer) clearTimeout(state.pollTimer);
    state.pollTimer = 0;
  }

  async function startRun() {
    if (!canOperate() || state.starting || (state.job && isActive(state.job))) return;
    state.starting = true;
    state.runNotice = '';
    if (currentRoute() !== 'today') navigate('today');
    else renderToday();
    try {
      const started = await api('/collect/run', {body: {
        reset_demo: Boolean(state.overview?.can_refresh_sample_data),
        imported_messages: state.extras.map((message) => message.email),
      }});
      if (!started || !started.job_id) throw new ApiError(500, 'The run did not start. Try again in a moment.');
      state.starting = false;
      beginJob({job_id: started.job_id, state: started.state || 'queued', steps: [], usage: null, elapsed_seconds: 0});
    } catch (error) {
      state.starting = false;
      if (error.status === 401) return;
      if (error.status === 409 && await tryResume()) {
        toast('A run is already in progress. Showing it live.');
        return;
      }
      state.runNotice = error.message;
      if (currentRoute() === 'today') renderToday();
    }
  }

  async function tryResume() {
    try {
      const overview = await api('/collect/overview');
      if (overview) state.overview = overview;
      if (overview && overview.active_job) {
        resumeJob(overview.active_job);
        return true;
      }
    } catch { /* fall through to the error message */ }
    return false;
  }

  function resumeJob(active) {
    const jobId = typeof active === 'string' ? active : active && (active.job_id || active.id);
    if (!jobId) return;
    const job = typeof active === 'object' ? {...active, job_id: jobId} : {job_id: jobId, state: 'running'};
    if (!job.state) job.state = 'running';
    beginJob(job);
  }

  function beginJob(job) {
    state.job = job;
    state.jobId = job.job_id;
    state.jobSeenAt = performance.now();
    state.elapsedShown = 0;
    state.pollFailures = 0;
    state.runNotice = '';
    render();
    pollJob(job.job_id);
  }

  function failJob(message) {
    stopTicker();
    state.job = {...(state.job || {}), state: 'failed', error: message};
    state.lastJob = state.job;
    render();
  }

  function pollJob(jobId) {
    stopPolling();
    const seq = state.pollSeq;
    const tick = async () => {
      if (seq !== state.pollSeq) return;
      let job;
      try {
        job = await api(`/collect/jobs/${enc(jobId)}`);
      } catch (error) {
        if (seq !== state.pollSeq || error.status === 401) return;
        if (error.status === 403 || error.status === 404) {
          failJob(error.message);
          return;
        }
        state.pollFailures += 1;
        if (state.pollFailures >= 60) {
          failJob('Lost contact with the server while the agent was running. Reload the page to check the result.');
          return;
        }
        if (state.timeline && state.job) updateTimeline(state.job);
        state.pollTimer = setTimeout(tick, POLL_MS * Math.min(5, state.pollFailures));
        return;
      }
      if (seq !== state.pollSeq) return;
      state.pollFailures = 0;
      state.job = {...(job || {}), job_id: (job && job.job_id) || jobId};
      state.jobSeenAt = performance.now();
      if (state.job.state === 'complete') {
        await finishJob(state.job);
        return;
      }
      if (state.job.state === 'failed') {
        stopTicker();
        state.lastJob = state.job;
        render();
        return;
      }
      if (currentRoute() === 'today') updateTimeline(state.job);
      state.pollTimer = setTimeout(tick, POLL_MS);
    };
    tick();
  }

  async function finishJob(job) {
    stopTicker();
    if (currentRoute() === 'today') updateTimeline(job);
    const seq = state.pollSeq;
    let run;
    try {
      const [loaded] = await Promise.all([
        job.run_id ? api(`/collect/runs/${enc(job.run_id)}`) : api('/collect/runs/latest'),
        sleep(reducedMotion() ? 0 : 700),
      ]);
      run = normaliseRun(loaded);
    } catch (error) {
      if (error.status === 401) return;
      failJob(`The run finished, but its results could not be loaded. ${error.message}`);
      return;
    }
    if (seq !== state.pollSeq || !state.user) return;
    Object.assign(state, {
      lastJob: job, job: null, run, runError: '', costs: null, selectedId: '', edits: {}, draftErrors: {},
      rejecting: '', rejectNote: '', cashError: '', animateTiles: true,
    });
    render();
    const followUps = toNumber(run && run.tiles.follow_ups) || 0;
    toast(`Morning run complete. ${followUps} ${plural(followUps, 'follow-up')} ready for approval.`, 'good');
    api('/collect/overview').then((overview) => {
      if (overview && state.user) state.overview = overview;
    }).catch(() => {});
  }

  function failedSection(job) {
    const steps = jobSteps(job);
    return h('div', {class: 'stack'},
      h('section', {class: 'card failure', role: 'alert'},
        h('div', {class: 'failure-head'},
          h('span', {class: 'failure-icon'}, icon('circle-x')),
          h('div', null,
            h('h2', {class: 'card-title'}, 'The run stopped before it finished'),
            h('p', {class: 'failure-text', id: 'run-error'}, (job && job.error) || 'The agent did not finish.'),
            h('p', {class: 'card-sub'}, 'Nothing was sent or changed. People approve everything that leaves.'))),
        h('div', {class: 'action-row'},
          canOperate() ? h('button', {class: 'btn btn-primary', type: 'button', onclick: () => startRun()}, icon('rotate-ccw'), 'Run again') : null,
          state.run ? h('button', {class: 'btn btn-secondary', type: 'button', onclick: () => { state.job = null; render(); }}, 'Show the last completed run') : null)),
      steps.length ? h('section', {class: 'card'},
        h('div', {class: 'card-head'}, h('h2', {class: 'card-title'}, icon('list-checks'), 'Steps before it stopped')),
        h('ol', {class: 'timeline'}, steps.map((step, index) => stepRow(step, index, false)))) : null);
  }

  /* ---------- Results ---------- */
  function animateValue(el, to, format) {
    const target = toNumber(to);
    if (target === null || reducedMotion()) return;
    const started = performance.now();
    const finalText = el.textContent;
    const frame = (now) => {
      if (!el.isConnected) return;
      const progress = Math.min(1, (now - started) / 900);
      const eased = 1 - Math.pow(1 - progress, 3);
      if (progress < 1) {
        format(el, target * eased);
        requestAnimationFrame(frame);
      } else {
        format(el, null, finalText);
      }
    };
    format(el, 0);
    requestAnimationFrame(frame);
  }

  function tile({key, label, value, display, money, sub, iconName, tone, link, animate}) {
    const valueEl = h('span', {class: 'tile-value'});
    const finalDisplay = money ? (display || '–') : (value === null || value === undefined ? '–' : fmtInt(value));
    if (money) setMoney(valueEl, finalDisplay);
    else valueEl.textContent = finalDisplay;
    if (animate) {
      animateValue(valueEl, value, (el, current, finalText) => {
        if (finalText !== undefined) {
          if (money) setMoney(el, finalDisplay);
          else el.textContent = finalDisplay;
        } else if (money) setMoney(el, inrFmt.format(current));
        else el.textContent = fmtInt(current);
      });
    }
    const props = {class: `tile tone-${tone}` + (link ? ' tile-link' : ''), dataset: {tile: key, value: value === null || value === undefined ? '' : String(value)}};
    if (link) Object.assign(props, {href: '#review', onclick: () => { state.filter = 'needs'; state.selectedId = ''; }});
    return h(link ? 'a' : 'div', props,
      h('div', {class: 'tile-head'}, h('span', {class: 'tile-icon'}, icon(iconName)), h('span', {class: 'tile-label'}, label)),
      valueEl,
      h('p', {class: 'tile-sub'}, h('span', null, sub), link ? icon('arrow-right') : null));
  }

  function resultsSection(run) {
    const tiles = run.tiles || {};
    const animate = state.animateTiles;
    state.animateTiles = false;
    const counts = draftCounts(run);
    const cleared = toNumber(tiles.invoices_cleared);
    const applied = toNumber(tiles.payments_applied);
    const cashSub = [
      cleared === null ? '' : `${fmtInt(cleared)} ${plural(cleared, 'invoice')} cleared`,
      applied === null ? '' : `${fmtInt(applied)} ${plural(applied, 'payment')} applied`,
    ].filter(Boolean).join(' · ');
    const followSub = counts.total ? (counts.proposed ? `${counts.proposed} waiting for approval` : 'All reviewed') : 'Open Review';
    return h('div', {class: 'stack'},
      h('section', {class: 'tiles', 'aria-label': 'This morning'},
        tile({key: 'cash_matched', label: 'Cash matched', value: tiles.cash_matched, display: tiles.cash_matched_display, money: true, sub: cashSub, iconName: 'banknote', tone: 'good', animate}),
        tile({key: 'chases_stopped', label: 'Chases stopped', value: tiles.chases_stopped, sub: 'No wrong reminders sent', iconName: 'bell-off', tone: 'info', animate}),
        tile({key: 'follow_ups', label: 'Follow-ups drafted', value: tiles.follow_ups, sub: followSub, iconName: 'pen-line', tone: 'red', link: true, animate}),
        tile({key: 'needs_person', label: 'Needs a person', value: tiles.needs_person, sub: 'Routed to the right owner', iconName: 'user-round-check', tone: 'attention', animate})),
      h('div', {class: 'results-grid'},
        h('div', {class: 'col'}, briefingCard(run), needsCard(run), stepsDisclosure()),
        h('div', {class: 'col'}, receiptCard(run), teamsCard(run))));
  }

  function briefingCard(run) {
    const text = String(run.briefing || '').trim();
    const fromTemplate = run.briefing_source === 'template';
    return h('section', {class: 'card', 'aria-labelledby': 'brief-title'},
      h('div', {class: 'card-head row'},
        h('h2', {class: 'card-title', id: 'brief-title'}, icon('sparkles'), 'Morning brief'),
        h('span', {class: 'badge ' + (fromTemplate ? 'badge-template' : 'badge-agent')}, icon(fromTemplate ? 'file-text' : 'bot'), fromTemplate ? 'Built from a template' : 'Written by the agent')),
      text ? h('div', {class: 'briefing'}, text.split(/\n{2,}/).map((paragraph) => h('p', null, paragraph))) : h('p', {class: 'muted'}, 'No brief for this run.'));
  }

  function needsCard(run) {
    const items = run.needs_person;
    return h('section', {class: 'card', 'aria-labelledby': 'needs-title'},
      h('div', {class: 'card-head row'},
        h('h2', {class: 'card-title', id: 'needs-title'}, icon('user-round-check'), 'Needs a person'),
        h('span', {class: 'count-pill'}, String(items.length))),
      items.length ? h('ul', {class: 'needs'}, items.map((item) => {
        const kind = NEEDS_KIND[item.kind] || {label: humanize(item.kind || 'Needs a look'), icon: 'circle-help', tone: 'neutral'};
        return h('li', {class: `need tone-${kind.tone}`, dataset: {kind: item.kind || ''}},
          h('span', {class: 'need-icon'}, icon(kind.icon)),
          h('div', {class: 'need-body'},
            h('p', {class: 'need-title'}, item.title || kind.label),
            h('p', {class: 'need-detail'}, [kind.label, item.detail].filter(Boolean).join(' · '))),
          item.owner ? h('span', {class: 'owner'}, icon('user-round'), item.owner) : null);
      })) : h('p', {class: 'muted'}, 'Nothing needs a person this morning.'));
  }

  function kvRow(label, value) {
    return h('div', {class: 'kv-row'}, h('dt', null, label), h('dd', null, value));
  }

  function receiptCard(run) {
    const receipt = run.receipt || {};
    const breakdown = Array.isArray(receipt.value_breakdown) ? receipt.value_breakdown : [];
    const cached = toNumber(receipt.cached_tokens);
    return h('section', {class: 'card receipt', 'aria-labelledby': 'receipt-title'},
      h('div', {class: 'card-head row'},
        h('h2', {class: 'card-title', id: 'receipt-title'}, icon('receipt-text'), 'Run receipt'),
        receipt.model ? h('span', {class: 'badge'}, modelName(receipt.model)) : null),
      h('div', {class: 'receipt-hero'},
        h('div', {class: 'hero-stat good'}, h('span', {class: 'hero-value'}, `≈ ${fmtInt(receipt.minutes_saved)} min`), h('span', {class: 'hero-label'}, 'of work prepared')),
        h('div', {class: 'hero-stat'}, h('span', {class: 'hero-value'}, fmtUsd(receipt.cost_usd)), h('span', {class: 'hero-label'}, 'AI cost of this run'))),
      h('dl', {class: 'kv'},
        kvRow('Model calls', fmtInt(receipt.calls)),
        kvRow('Tokens', fmtInt(receipt.total_tokens) + (cached ? ` (${fmtInt(cached)} cached)` : '')),
        kvRow('Time', fmtDuration(receipt.elapsed_seconds))),
      breakdown.length ? h('div', {class: 'breakdown'},
        h('p', {class: 'breakdown-title'}, `How the ${fmtInt(receipt.minutes_saved)} minutes add up`),
        h('ul', null, breakdown.map((line) => {
          const count = toNumber(line.count) || 0;
          const each = toNumber(line.minutes_each) || 0;
          return h('li', null, h('span', null, `${line.label}: ${fmtInt(count)} × ${fmtInt(each)} min`), h('span', {class: 'num'}, `${fmtInt(count * each)} min`));
        }))) : null);
  }

  function adaptiveCard(preview) {
    const facts = Array.isArray(preview.facts) ? preview.facts : [];
    const sections = Array.isArray(preview.sections) ? preview.sections : [];
    return h('div', {class: 'teams-frame', role: 'group', 'aria-label': 'Teams card preview'},
      h('div', {class: 'teams-msg'},
        h('span', {class: 'teams-avatar', 'aria-hidden': 'true'}, icon('bot')),
        h('div', {style: {minWidth: '0'}},
          h('div', {class: 'teams-msg-meta'}, h('span', {class: 'teams-sender'}, 'FinPilot Collect'), h('span', null, 'via Workflows')),
          h('div', {class: 'ac'},
            preview.title ? h('p', {class: 'ac-title'}, preview.title) : null,
            preview.subtitle ? h('p', {class: 'ac-subtle'}, preview.subtitle) : null,
            facts.length ? h('div', {class: 'ac-facts'}, facts.map((fact) => [h('span', {class: 'ac-fact-label'}, fact.label), h('span', {class: 'ac-fact-value'}, fact.value)])) : null,
            sections.map((section) => h('div', {class: 'ac-section'},
              section.heading ? h('p', {class: 'ac-heading'}, section.heading) : null,
              h('ul', {class: 'ac-lines'}, (Array.isArray(section.lines) ? section.lines : []).map((line) => h('li', null, line))))),
            preview.footer ? h('p', {class: 'ac-footer'}, preview.footer) : null,
            h('div', {class: 'ac-actions'}, h('a', {class: 'ac-button', href: '#review'}, preview.button || 'Review and approve'))))));
  }

  function teamsCard(run) {
    const teams = run.teams || {};
    const preview = teams.preview && typeof teams.preview === 'object' ? teams.preview : null;
    const parts = [h('div', {class: 'card-head row'},
      h('h2', {class: 'card-title', id: 'teams-title'}, icon('messages-square'), 'Teams morning brief'),
      teams.posted ? null : h('span', {class: 'badge badge-muted'}, 'Preview'))];
    if (teams.posted) {
      const time = fmtTime(teams.posted_at);
      parts.push(h('p', {class: 'teams-posted', dataset: {teams: 'posted'}}, icon('circle-check'), `Posted to Teams ✓${time ? ' ' + time : ''}`));
      if (preview) parts.push(h('details', {class: 'teams-details'}, h('summary', null, 'Show the card'), adaptiveCard(preview)));
    } else {
      parts.push(h('p', {class: 'card-sub', style: {marginTop: '-8px'}}, teams.configured ? 'Ready to post to the collections channel.' : 'The card the collections channel sees in Microsoft Teams.'));
      if (teams.error) parts.push(h('div', {style: {marginTop: '12px'}}, inlineAlert(`The Teams post did not go through. ${teams.error}`)));
      if (preview) parts.push(adaptiveCard(preview));
      if (teams.configured && canOperate()) {
        parts.push(h('div', {class: 'action-row', style: {marginTop: '14px'}},
          h('button', {class: 'btn btn-secondary', type: 'button', id: 'post-teams', disabled: state.busy.has('teams'), onclick: postTeams}, icon('send'), 'Post to Teams')));
      }
    }
    return h('section', {class: 'card teams-card', 'aria-labelledby': 'teams-title', dataset: {teamsState: teams.posted ? 'posted' : 'preview'}}, parts);
  }

  async function postTeams() {
    if (!state.run || state.busy.has('teams')) return;
    state.busy.add('teams');
    render();
    try {
      const result = await api(`/collect/runs/${enc(state.run.run_id)}/teams`, {body: {}});
      if (result && result.teams) state.run.teams = {...state.run.teams, ...result.teams};
      toast(state.run.teams.posted ? 'Posted to Teams.' : 'Teams did not confirm the post.', state.run.teams.posted ? 'good' : 'bad');
    } catch (error) {
      if (error.status !== 401) toast(error.message, 'bad');
    } finally {
      state.busy.delete('teams');
      render();
    }
  }

  function stepsDisclosure() {
    const job = state.lastJob;
    const steps = jobSteps(job);
    if (!job || !steps.length) return null;
    return h('details', {class: 'card steps-details'},
      h('summary', null, icon('list-checks'), `How the agent got here: ${steps.length} ${plural(steps.length, 'step')} in ${fmtDuration(job.elapsed_seconds)}`, icon('chevron-right', 'chev')),
      h('ol', {class: 'timeline timeline-compact'}, steps.map((step, index) => stepRow(step, index, false))));
  }

  /* ---------- Review ---------- */
  const FILTERS = [
    {id: 'all', label: 'All', test: () => true},
    {id: 'needs', label: 'Needs approval', test: (c) => Boolean(c.draft && c.draft.state === 'proposed')},
    {id: 'stopped', label: 'Stopped', test: (c) => STOPPED_STEPS.has(c.step)},
  ];

  function renderReview() {
    const view = $('#view-review');
    if (state.loading && !state.run) {
      view.dataset.state = 'loading';
      fill(view, loadingCard('Loading the review…'));
      return;
    }
    if (!state.run) {
      view.dataset.state = state.loadError || state.runError ? 'error' : 'empty';
      fill(view, state.loadError || state.runError ? errorCard(state.loadError || state.runError, loadCore) : emptyReview());
      return;
    }
    view.dataset.state = 'ready';
    const run = state.run;
    const filter = FILTERS.find((f) => f.id === state.filter) || FILTERS[0];
    const visible = run.customers.filter(filter.test);
    let selected = visible.find((c) => c.customer_id === state.selectedId);
    if (!selected) {
      selected = visible.find((c) => c.draft && c.draft.state === 'proposed') || visible[0] || null;
      state.selectedId = selected ? selected.customer_id : '';
    }
    fill(view,
      reviewHeader(run),
      state.job && isActive(state.job) ? h('p', {class: 'notice'}, icon('loader-circle'), 'A new run is in progress. This review shows the previous run until it finishes.') : null,
      cashBar(run),
      h('div', {class: 'review-grid'},
        customerList(run, visible),
        selected ? customerDetail(selected) : h('div', {class: 'card placeholder'}, h('p', null, 'No customers match this filter.'))));
    autosizeAll(view);
  }

  function emptyReview() {
    return h('div', {class: 'card placeholder'},
      h('span', {class: 'icon-big'}, icon('inbox')),
      h('h2', null, 'Nothing to review yet'),
      h('p', null, 'Run the morning agent on Today. It prepares the cash application and every follow-up for you to approve here.'),
      h('a', {class: 'btn btn-primary', href: '#today'}, icon('sunrise'), 'Go to Today'));
  }

  function reviewHeader(run) {
    const counts = draftCounts(run);
    let headline = 'No follow-ups to approve this morning';
    if (counts.proposed) headline = `${counts.proposed} ${plural(counts.proposed, 'follow-up')} waiting for approval`;
    else if (counts.total) headline = 'All follow-ups are reviewed';
    return h('header', {class: 'page-head'},
      h('div', {class: 'page-head-text'},
        run.today_display ? h('p', {class: 'eyebrow'}, icon('calendar'), run.today_display) : null,
        h('h1', {class: 'headline'}, headline),
        h('p', {class: 'dataset'}, 'Nothing leaves FinPilot until a person approves it.')));
  }

  function csvUrl(run) {
    return `${API_BASE}/collect/runs/${enc(run.run_id)}/netsuite-import.csv`;
  }

  function cashBar(run) {
    const cash = run.cash_application;
    const proposals = cash.proposals;
    const approvable = cash.approvable_ids;
    const approved = toNumber(cash.approved_count) || proposals.filter((p) => p.state === 'approved').length;
    const creatioMock = run.data_source === 'creatio';
    const csvReady = !creatioMock && (Boolean(cash.csv_ready) || approved > 0);
    const busy = state.busy.has('cash');
    let summary = 'No payments to apply this morning.';
    if (approvable.length) summary = `${approvable.length} ${plural(approvable.length, 'payment')} ready to apply` + (run.tiles.cash_matched_display ? ` · ${run.tiles.cash_matched_display}` : '');
    else if (approved) summary = creatioMock
      ? `${approved} ${plural(approved, 'mock payment')} approved in FinPilot.`
      : `${approved} ${plural(approved, 'payment')} approved and ready for NetSuite.`;
    const actions = [];
    if (approvable.length && isController()) {
      actions.push(h('button', {class: 'btn btn-primary', type: 'button', id: 'approve-cash', disabled: busy, onclick: approveCash},
        busy ? h('span', {class: 'spinner spinner-light', 'aria-hidden': 'true'}) : icon('circle-check'), 'Approve cash application'));
    } else if (approvable.length) {
      actions.push(h('p', {class: 'hint'}, 'A controller approves the cash application.'));
    }
    if (csvReady && canOperate()) {
      actions.push(h('a', {class: 'btn btn-secondary', id: 'netsuite-csv', href: csvUrl(run), download: `netsuite-import-${run.run_id}.csv`, onclick: (event) => downloadCsv(event, run)},
        state.busy.has('csv') ? h('span', {class: 'spinner', 'aria-hidden': 'true'}) : icon('file-spreadsheet'), 'Download NetSuite import (CSV)'));
    }
    if (approved > 0 && isController() && !creatioMock) {
      actions.push(h('button', {class: 'btn btn-primary', type: 'button', id: 'post-netsuite', disabled: state.busy.has('post'), onclick: postNetSuite},
        state.busy.has('post') ? h('span', {class: 'spinner spinner-light', 'aria-hidden': 'true'}) : icon('cloud-upload'), 'Post to NetSuite'));
    }
    return h('section', {class: 'card cash-bar', 'aria-labelledby': 'cash-title'},
      h('div', {class: 'cash-top'},
        h('div', {class: 'cash-title'},
          h('h2', {class: 'card-title', id: 'cash-title'}, icon('banknote'), 'Cash application'),
          h('p', {class: 'cash-summary'}, summary)),
        actions.length ? h('div', {class: 'cash-actions'}, actions) : null),
      state.cashError ? inlineAlert(state.cashError) : null,
      proposals.length ? h('ul', {class: 'cash-list'}, proposals.map(proposalItem)) : null);
  }

  function proposalItem(proposal) {
    const info = PROPOSAL_STATE[proposal.state] || {label: humanize(proposal.state || 'Pending'), tone: 'neutral'};
    const invoices = Array.isArray(proposal.applied_invoices) ? proposal.applied_invoices : [];
    const tds = toNumber(proposal.tds);
    const how = [proposal.status_label || proposal.status, tds ? `TDS ${proposal.tds_display || proposal.tds}` : ''].filter(Boolean).join(' · ');
    const refList = [proposal.bank_reference || proposal.bank_transaction_id, ...invoices].filter(Boolean);
    // Keep each reference whole: IDs such as DEMO-INV-1002 must not break at their hyphens.
    const refs = refList.length ? refList.map((ref, i) => [i ? ' · ' : '', h('span', {class: 'nowrap'}, ref)]) : null;
    const amount = toNumber(proposal.net_cash) ? proposal.net_cash_display || proposal.net_cash : '';
    return h('li', {class: 'proposal' + (proposal.state === 'approved' ? ' is-approved' : ''), dataset: {proposalId: proposal.proposal_id || '', state: proposal.state || ''}, title: proposal.reasoning || ''},
      h('div', {class: 'proposal-line'},
        h('span', {class: 'proposal-name'}, proposal.customer_name || 'Unidentified'),
        h('span', {class: 'proposal-amount' + (amount ? '' : ' is-empty')}, amount || 'No cash')),
      h('div', {class: 'proposal-line'},
        h('span', {class: `chip sev-${info.tone}`}, info.label),
        how ? h('span', {class: 'proposal-how'}, how) : null),
      refs ? h('span', {class: 'proposal-meta'}, refs) : null);
  }

  function filenameFrom(disposition) {
    const header = String(disposition || '');
    const star = header.match(/filename\*\s*=\s*(?:UTF-8'')?([^;]+)/i);
    const plain = header.match(/filename\s*=\s*"?([^";]+)"?/i);
    let name = '';
    try { name = star ? decodeURIComponent(star[1].trim().replace(/^"|"$/g, '')) : plain ? plain[1].trim() : ''; } catch { name = ''; }
    name = name.replace(/[^A-Za-z0-9._-]+/g, '-');
    return /\.csv$/i.test(name) ? name : '';
  }

  // Fetch the CSV instead of following the link, so a 4xx/5xx answer shows its message instead of a broken file.
  async function downloadCsv(event, run) {
    event.preventDefault();
    if (state.busy.has('csv')) return;
    state.busy.add('csv');
    state.cashError = '';
    renderReview();
    try {
      let response;
      try {
        response = await fetch(csvUrl(run), {credentials: 'same-origin', headers: {Accept: 'text/csv'}});
      } catch {
        throw new ApiError(0, 'Could not reach the server. Check the connection and try again.');
      }
      if (!response.ok) {
        let detail = '';
        try { detail = detailText((await response.json()).detail); } catch { detail = ''; }
        if (response.status === 401) {
          onSessionLost(detail);
          return;
        }
        throw new ApiError(response.status, detail || STATUS_MESSAGES[response.status] || `The download failed (${response.status}).`);
      }
      const blob = await response.blob();
      const name = filenameFrom(response.headers.get('content-disposition')) || `netsuite-import-${run.run_id}.csv`;
      const url = URL.createObjectURL(blob);
      const link = h('a', {href: url, download: name, hidden: true});
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      toast('NetSuite import downloaded. Import it in NetSuite to apply the cash.', 'good');
    } catch (error) {
      state.cashError = error.message;
    } finally {
      state.busy.delete('csv');
      if (state.user && currentRoute() === 'review') renderReview();
    }
  }

  async function approveCash() {
    const run = state.run;
    if (!run || state.busy.has('cash')) return;
    state.busy.add('cash');
    state.cashError = '';
    renderReview();
    try {
      const result = await api(`/collect/runs/${enc(run.run_id)}/cash/approve`, {body: {}});
      if (result && result.cash_application && state.run === run) {
        run.cash_application = result.cash_application;
        normaliseRun(run);
      }
      toast('Cash application approved. The NetSuite import is ready.', 'good');
    } catch (error) {
      if (error.status === 401) return;
      state.cashError = error.message;
    } finally {
      state.busy.delete('cash');
      if (currentRoute() === 'review') renderReview();
    }
  }

  async function postNetSuite() {
    const run = state.run;
    if (!run || state.busy.has('post')) return;
    state.busy.add('post');
    state.cashError = '';
    renderReview();
    try {
      const result = await api(`/collect/runs/${enc(run.run_id)}/netsuite/post-approved`, {method: 'POST', body: {}});
      if (result && result.job_id) {
        toast(`Posting ${result.proposals} proposals to NetSuite...`, 'info');
        // Optionally load job status to show progress
        if (currentRoute() === 'review') renderReview();
      }
    } catch (error) {
      if (error.status === 401) return;
      state.cashError = error.message;
    } finally {
      state.busy.delete('post');
      if (currentRoute() === 'review') renderReview();
    }
  }

  function draftStateLabel(customer) {
    const draft = customer.draft;
    if (!draft) return null;
    if (draft.state === 'approved') return h('span', {class: 'draft-state is-approved'}, icon('circle-check'), 'Approved');
    if (draft.state === 'rejected') return h('span', {class: 'draft-state is-rejected'}, icon('circle-x'), 'Rejected');
    return h('span', {class: 'draft-state is-proposed'}, icon('pen-line'), 'Draft ready');
  }

  function customerList(run, visible) {
    const counts = Object.fromEntries(FILTERS.map((f) => [f.id, run.customers.filter(f.test).length]));
    const groups = [];
    const byManager = new Map();
    for (const customer of visible) {
      const manager = customer.account_manager || 'Unassigned';
      if (!byManager.has(manager)) {
        const group = {manager, customers: []};
        byManager.set(manager, group);
        groups.push(group);
      }
      byManager.get(manager).customers.push(customer);
    }
    return h('aside', {class: 'card list-card', 'aria-label': 'Customers'},
      h('div', {class: 'seg', role: 'group', 'aria-label': 'Filter customers'}, FILTERS.map((f) => h('button', {
        type: 'button', 'aria-pressed': String(state.filter === f.id), dataset: {filter: f.id},
        onclick: () => { state.filter = f.id; state.selectedId = ''; renderReview(); },
      }, f.label, h('span', {class: 'seg-count'}, String(counts[f.id]))))),
      groups.length ? groups.map((group) => h('div', {class: 'group', dataset: {manager: group.manager}},
        h('p', {class: 'group-head'}, h('span', null, group.manager), h('span', null, String(group.customers.length))),
        group.customers.map((customer) => h('button', {
          type: 'button', class: 'cust', 'aria-pressed': String(customer.customer_id === state.selectedId), dataset: {customerId: customer.customer_id},
          onclick: () => selectCustomer(customer.customer_id),
        },
        h('span', {class: 'cust-top'}, h('span', {class: 'cust-name'}, customer.customer_name), h('span', {class: 'cust-amount'}, customer.open_amount_display || '')),
        h('span', {class: 'cust-bottom'}, stepChip(customer), draftStateLabel(customer)))))) : h('p', {class: 'list-empty'}, 'No customers match this filter.'));
  }

  function selectCustomer(customerId) {
    state.selectedId = customerId;
    state.rejecting = '';
    state.rejectNote = '';
    renderReview();
    const detail = $('#customer-detail');
    if (detail && detail.getBoundingClientRect().top < 70) detail.scrollIntoView({block: 'start', behavior: reducedMotion() ? 'auto' : 'smooth'});
  }

  function customerDetail(customer) {
    const info = stepInfo(customer);
    const amountLabel = customer.step === 'no_chase' ? 'Covered by payment' : 'Open amount';
    return h('article', {class: 'card detail', id: 'customer-detail', 'aria-labelledby': 'detail-name', dataset: {detailFor: customer.customer_id}},
      h('header', {class: 'detail-head'},
        h('div', {class: 'detail-id'},
          h('div', {class: 'detail-name-row'}, h('h2', {class: 'detail-name', id: 'detail-name'}, customer.customer_name), stepChip(customer, 'chip-lg')),
          h('p', {class: 'detail-contact'}, [customer.contact_name, customer.contact_email, customer.account_manager ? `Account manager ${customer.account_manager}` : ''].filter(Boolean).join(' · '))),
        customer.open_amount_display ? h('div', {class: 'detail-side'},
          h('p', {class: 'detail-amount'}, customer.open_amount_display),
          h('p', {class: 'detail-amount-label'}, amountLabel)) : null),
      h('section', {'aria-label': 'Why'},
        h('div', {class: 'section-head'},
          h('h3', {class: 'section-title'}, 'Why'),
          h('button', {class: 'btn btn-secondary btn-sm', type: 'button', id: 'ask-why', onclick: (event) => openAsk(customer, event.currentTarget)}, icon('message-circle-question'), 'Ask why')),
        h('p', {class: 'why-text'}, customer.reason || `${info.label}.`),
        customer.evidence.length ? h('div', {class: 'quotes'}, customer.evidence.map(evidenceQuote)) : null),
      customer.invoices.length ? h('section', {'aria-label': 'Invoices'},
        h('h3', {class: 'section-title'}, customer.invoices.length === 1 ? 'Invoice' : `Invoices (${customer.invoices.length})`),
        invoiceTable(customer.invoices)) : null,
      customer.draft ? draftCard(customer) : outcomeCard(customer));
  }

  function evidenceQuote(item) {
    const meta = [
      h('span', {class: 'src'}, item.source_id || 'Source'),
      item.signal_type ? h('span', null, SIGNAL_LABELS[item.signal_type] || humanize(item.signal_type)) : null,
      item.sender ? h('span', null, item.sender) : null,
      item.received_at ? h('span', null, fmtDayTime(item.received_at)) : null,
    ];
    return h('figure', {class: 'quote'},
      h('blockquote', {class: 'quote-text'}, `“${String(item.quote || '').trim()}”`),
      h('figcaption', {class: 'quote-meta'}, meta));
  }

  function invoiceTable(invoices) {
    return h('div', {class: 'table-wrap'}, h('table', {class: 'table'},
      h('thead', null, h('tr', null, h('th', null, 'Invoice'), h('th', {class: 'r'}, 'Amount'), h('th', null, 'Due'), h('th', null, 'Overdue'), h('th', null, 'Next step'))),
      h('tbody', null, invoices.map((invoice) => {
        const days = toNumber(invoice.days_overdue);
        return h('tr', null,
          h('td', {class: 'mono'}, invoice.invoice_number),
          h('td', {class: 'r num'}, invoice.amount_display || invoice.amount || ''),
          h('td', {class: 'num'}, fmtDate(invoice.due_date)),
          h('td', {class: 'num'}, days && days > 0 ? `${fmtInt(days)} ${plural(days, 'day')}` : 'Not due'),
          h('td', null, invoice.step ? stepChip(invoice) : null, invoice.note ? h('span', {class: 'sub'}, invoice.note) : null));
      }))));
  }

  function outcomeCard(customer) {
    const info = stepInfo(customer);
    return h('section', {class: `outcome sev-${info.severity}`, 'aria-label': 'Outcome', dataset: {outcome: customer.step || ''}},
      h('span', {class: 'outcome-icon'}, icon(info.icon)),
      h('div', null,
        h('p', {class: 'outcome-title'}, info.label),
        customer.reason ? h('p', {class: 'outcome-text'}, customer.reason) : null,
        NEXT_STEP_NOTES[customer.step] ? h('p', {class: 'outcome-next'}, NEXT_STEP_NOTES[customer.step]) : null));
  }

  function safeUrl(url, scheme) {
    const text = String(url || '');
    return scheme === 'https' ? (/^https:\/\//i.test(text) ? text : '') : (/^mailto:/i.test(text) ? text : '');
  }

  function draftCard(customer) {
    const draft = customer.draft;
    const id = draft.draft_id;
    const proposed = draft.state === 'proposed';
    const edit = state.edits[id] || {subject: draft.subject || '', body: draft.body || ''};
    const dirty = proposed && (edit.subject !== (draft.subject || '') || edit.body !== (draft.body || ''));
    const busy = state.busy.has('draft:' + id);
    const error = state.draftErrors[id];
    const to = draft.to_name ? [h('span', null, draft.to_name), draft.to ? h('span', {class: 'addr'}, ` <${draft.to}>`) : null] : draft.to || customer.contact_email || '';
    const badges = [
      h('span', {class: 'badge ' + (draft.source === 'template' ? 'badge-template' : 'badge-agent')}, icon(draft.source === 'template' ? 'file-text' : 'bot'), draft.source === 'template' ? 'Template' : 'Written by the agent'),
      draft.edited ? h('span', {class: 'badge'}, icon('pencil'), 'Edited') : null,
    ];

    let subjectRow;
    let bodyEl;
    if (proposed && canDecide()) {
      const subject = h('input', {class: 'mail-subject', id: 'draft-subject', type: 'text', maxlength: '200', value: edit.subject, 'aria-label': 'Subject', disabled: busy});
      const body = h('textarea', {class: 'mail-body', id: 'draft-body', 'aria-label': 'Message', rows: '10', disabled: busy, spellcheck: 'true'});
      body.value = edit.body;
      const onEdit = () => {
        state.edits[id] = {subject: subject.value, body: body.value};
        delete state.draftErrors[id];
        const save = $('#save-draft');
        if (save) save.disabled = subject.value === (draft.subject || '') && body.value === (draft.body || '');
        const alert = $('#draft-error');
        if (alert) alert.remove();
        autosize(body);
      };
      subject.addEventListener('input', onEdit);
      body.addEventListener('input', onEdit);
      subjectRow = h('div', {class: 'mail-row'}, h('label', {class: 'mail-label', for: 'draft-subject'}, 'Subject'), subject);
      bodyEl = body;
    } else {
      subjectRow = h('div', {class: 'mail-row'}, h('span', {class: 'mail-label'}, 'Subject'), h('span', {class: 'mail-subject-text'}, draft.subject || ''));
      bodyEl = h('div', {class: 'mail-text', id: 'draft-text'}, draft.body || '');
    }

    const checks = Array.isArray(draft.checks) ? draft.checks : [];
    return h('section', {class: 'draft', 'aria-label': 'Follow-up email', dataset: {draftId: id, state: draft.state}},
      h('div', {class: 'draft-head'},
        h('h3', {class: 'draft-head-title'}, icon('mail'), 'Follow-up email'),
        h('div', {class: 'draft-badges'}, badges)),
      h('div', {class: 'mail'},
        h('div', {class: 'mail-row'}, h('span', {class: 'mail-label'}, 'To'), h('span', {class: 'mail-value'}, to)),
        h('div', {class: 'mail-row'}, h('span', {class: 'mail-label'}, 'From'), h('span', {class: 'mail-value'}, draft.from_name || customer.account_manager || '')),
        subjectRow,
        bodyEl),
      checks.length ? h('ul', {class: 'checks', 'aria-label': 'Checks passed'}, checks.map((check) => h('li', null, icon('circle-check'), check))) : null,
      h('div', {class: 'draft-foot'},
        error ? h('div', {id: 'draft-error'}, inlineAlert(error)) : null,
        proposed ? proposedActions(customer, draft, dirty, busy) : decidedActions(draft)));
  }

  function proposedActions(customer, draft, dirty, busy) {
    const id = draft.draft_id;
    if (!canDecide()) return h('p', {class: 'hint', style: {textAlign: 'left'}}, 'Waiting for the account manager to approve.');
    if (state.rejecting === id) {
      const note = h('textarea', {class: 'reject-note', id: 'reject-note', maxlength: '500', placeholder: 'For example: the customer called and is paying today.'});
      note.value = state.rejectNote;
      note.addEventListener('input', () => { state.rejectNote = note.value; });
      requestAnimationFrame(() => note.focus());
      return h('div', {class: 'reject-box'},
        h('label', {for: 'reject-note'}, 'Reason for rejecting'),
        note,
        h('div', {class: 'action-row'},
          h('button', {class: 'btn btn-danger', type: 'button', disabled: busy, onclick: () => decide(customer, 'reject')}, icon('circle-x'), 'Confirm reject'),
          h('button', {class: 'btn btn-ghost', type: 'button', disabled: busy, onclick: () => { state.rejecting = ''; state.rejectNote = ''; delete state.draftErrors[id]; renderReview(); }}, 'Cancel')));
    }
    return h('div', {class: 'action-row'},
      h('button', {class: 'btn btn-primary', type: 'button', id: 'approve-draft', disabled: busy, onclick: () => decide(customer, 'approve')},
        busy ? h('span', {class: 'spinner spinner-light', 'aria-hidden': 'true'}) : icon('check'), 'Approve'),
      h('button', {class: 'btn btn-secondary', type: 'button', id: 'save-draft', disabled: busy || !dirty, onclick: () => decide(customer, 'edit')}, icon('save'), 'Save edits'),
      h('span', {class: 'spacer'}),
      h('button', {class: 'btn btn-danger', type: 'button', id: 'reject-draft', disabled: busy, onclick: () => { state.rejecting = id; delete state.draftErrors[id]; renderReview(); }}, icon('x'), 'Reject'));
  }

  function decidedActions(draft) {
    const who = draft.decided_by ? ` by ${draft.decided_by}` : '';
    const when = draft.decided_at ? ` at ${fmtTime(draft.decided_at)}` : '';
    if (draft.state === 'rejected') {
      return h('div', {class: 'stack', style: {gap: '8px'}},
        h('p', {class: 'draft-status is-rejected', dataset: {status: 'rejected'}}, icon('circle-x'), `Rejected${who}${when}`),
        draft.note ? h('p', {class: 'muted'}, `Note: ${draft.note}`) : null);
    }
    const outlook = safeUrl(draft.outlook_url, 'https');
    const mailto = safeUrl(draft.mailto_url, 'mailto');
    return h('div', {class: 'stack', style: {gap: '14px'}},
      h('p', {class: 'draft-status is-approved', dataset: {status: 'approved'}}, icon('circle-check'), `Approved${who}${when}. Send it from your mailbox.`),
      h('div', {class: 'action-row'},
        outlook ? h('a', {class: 'btn btn-primary', href: outlook, target: '_blank', rel: 'noopener noreferrer'}, icon('external-link'), 'Open in Outlook') : null,
        mailto ? h('a', {class: 'btn btn-secondary', href: mailto}, icon('mail'), 'Open in mail app') : null,
        h('button', {class: 'btn btn-secondary', type: 'button', id: 'copy-draft', onclick: () => copyDraft(draft)}, icon('copy'), 'Copy text')));
  }

  async function decide(customer, action) {
    const draft = customer.draft;
    if (!draft || state.busy.has('draft:' + draft.draft_id)) return;
    const id = draft.draft_id;
    const edit = state.edits[id];
    const dirty = edit && (edit.subject !== (draft.subject || '') || edit.body !== (draft.body || ''));
    delete state.draftErrors[id];
    let requests;
    if (action === 'reject') {
      const note = state.rejectNote.trim();
      if (!note) {
        state.draftErrors[id] = 'Add a note so the account manager knows why the draft was rejected.';
        renderReview();
        return;
      }
      requests = [{action: 'reject', note}];
    } else if (action === 'edit') {
      if (!dirty) return;
      const problem = localDraftProblem(edit);
      if (problem) {
        state.draftErrors[id] = problem;
        renderReview();
        return;
      }
      requests = [{action: 'edit', subject: edit.subject, body: edit.body}];
    } else {
      if (dirty) {
        const problem = localDraftProblem(edit);
        if (problem) {
          state.draftErrors[id] = problem;
          renderReview();
          return;
        }
      }
      requests = dirty ? [{action: 'edit', subject: edit.subject, body: edit.body}, {action: 'approve'}] : [{action: 'approve'}];
    }
    state.busy.add('draft:' + id);
    renderReview();
    try {
      for (const payload of requests) {
        const updated = await api(`/collect/drafts/${enc(id)}/decision`, {body: payload});
        if (updated && typeof updated === 'object') customer.draft = {...customer.draft, ...updated};
        if (payload.action === 'edit') delete state.edits[id];
      }
      if (action === 'reject') {
        state.rejecting = '';
        state.rejectNote = '';
      }
      toast(action === 'approve' ? `Approved. Open it in Outlook to send it to ${customer.contact_name || customer.customer_name}.` : action === 'edit' ? 'Edits saved. All checks passed.' : 'Draft rejected. Nothing will be sent.', 'good');
    } catch (error) {
      if (error.status === 401) return;
      state.draftErrors[id] = error.message;
      if (error.status === 409) refreshRun();
    } finally {
      state.busy.delete('draft:' + id);
      if (currentRoute() === 'review') renderReview();
      renderReviewCount();
    }
  }

  function localDraftProblem(edit) {
    if (edit.subject.trim().length < 5) return 'The subject needs at least 5 characters.';
    if (edit.body.trim().length < 80) return 'The message needs at least 80 characters.';
    return '';
  }

  async function refreshRun() {
    if (!state.run) return;
    try {
      const run = normaliseRun(await api(`/collect/runs/${enc(state.run.run_id)}`));
      if (run) {
        state.run = run;
        if (currentRoute() === 'review') renderReview();
      }
    } catch { /* keep the current view */ }
  }

  async function copyDraft(draft) {
    const text = `Subject: ${draft.subject || ''}\n\n${draft.body || ''}`;
    let copied = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch { copied = false; }
    if (!copied) {
      const area = h('textarea', {style: {position: 'fixed', top: '-1000px', opacity: '0'}, readonly: true});
      area.value = text;
      document.body.append(area);
      area.select();
      try { copied = document.execCommand('copy'); } catch { copied = false; }
      area.remove();
    }
    const button = $('#copy-draft');
    if (copied && button) {
      fill(button, icon('check'), 'Copied');
      setTimeout(() => { if (button.isConnected) fill(button, icon('copy'), 'Copy text'); }, 2000);
    }
    toast(copied ? 'Copied the email text.' : 'Could not copy. Select the text and copy it by hand.', copied ? 'good' : 'bad');
  }

  function autosize(textarea) {
    if (!textarea || !textarea.isConnected) return;
    textarea.style.height = 'auto';
    textarea.style.height = Math.min(Math.max(textarea.scrollHeight + 2, 200), 640) + 'px';
  }

  function autosizeAll(root) {
    requestAnimationFrame(() => root.querySelectorAll('textarea.mail-body').forEach(autosize));
  }

  /* ---------- Ask why (side panel) ---------- */
  let askContext = null;

  function openAsk(customer, trigger) {
    closeOverlays();
    const info = stepInfo(customer);
    const question = `Why is ${customer.customer_name} on “${info.label}” this morning?`;
    const textarea = h('textarea', {class: 'input', id: 'ask-question', maxlength: String(QUESTION_MAX), rows: '3', 'aria-label': 'Your question'});
    textarea.value = question;
    const answer = h('div', {class: 'drawer-body', id: 'ask-answer', 'aria-live': 'polite'});
    const submit = h('button', {class: 'btn btn-primary', type: 'submit', id: 'ask-submit'}, icon('send'), 'Ask');
    const form = h('form', {class: 'drawer-form', novalidate: true},
      textarea,
      h('div', {class: 'row'},
        h('div', {class: 'suggestions'},
          ['What evidence supports this?', 'What happens after I approve?'].map((text) => h('button', {class: 'suggestion', type: 'button', onclick: () => { textarea.value = text; ask(); }}, text))),
        submit));
    const panel = h('aside', {class: 'drawer', id: 'ask-panel', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'ask-title'},
      h('div', {class: 'drawer-head'},
        h('div', null, h('h2', {class: 'drawer-title', id: 'ask-title'}, 'Ask why'), h('p', {class: 'drawer-sub'}, `${customer.customer_name} · ${info.label}`)),
        h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: closeOverlays}, icon('x'))),
      form,
      answer,
      h('p', {class: 'drawer-foot'}, icon('shield-check'), h('span', null, 'The agent answers from this morning’s run. It cannot send or change anything.')));
    const scrim = h('div', {class: 'scrim', onclick: closeOverlays});
    document.body.append(scrim, panel);
    askContext = {customer, panel, scrim, textarea, answer, submit, trigger, seq: 0};
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      ask();
    });
    ask();
  }

  async function ask() {
    const context = askContext;
    if (!context) return;
    const question = context.textarea.value.trim();
    if (question.length < QUESTION_MIN || question.length > QUESTION_MAX) {
      fill(context.answer, inlineAlert(`Ask a question between ${QUESTION_MIN} and ${QUESTION_MAX} characters.`));
      return;
    }
    const seq = ++context.seq;
    context.submit.disabled = true;
    fill(context.answer, h('p', {class: 'answer-loading'}, h('span', {class: 'spinner', 'aria-hidden': 'true'}), 'Looking at this morning’s evidence…'));
    try {
      const result = await api('/collect/ask', {body: {customer_id: context.customer.customer_id, question}});
      if (askContext !== context || seq !== context.seq) return;
      const text = String((result && result.answer) || '').trim() || 'The agent did not return an answer.';
      fill(context.answer, h('p', {class: 'answer-q'}, question), h('div', {class: 'answer', id: 'ask-answer-text'}, text));
    } catch (error) {
      if (askContext !== context || error.status === 401) return;
      fill(context.answer, inlineAlert(error.message));
    } finally {
      if (askContext === context) context.submit.disabled = false;
    }
  }

  /* ---------- Cost and trust ---------- */
  async function loadCosts() {
    if (state.costsLoading) return;
    state.costsLoading = true;
    state.costsError = '';
    try {
      state.costs = await api('/collect/costs');
    } catch (error) {
      if (error.status === 401) return;
      state.costsError = error.message;
    } finally {
      state.costsLoading = false;
    }
    if (currentRoute() === 'costs') renderCosts();
  }

  function renderCosts() {
    const view = $('#view-costs');
    const header = h('header', {class: 'page-head'},
      h('div', {class: 'page-head-text'},
        h('p', {class: 'eyebrow'}, icon('shield-check'), 'Financial governance'),
        h('h1', {class: 'headline'}, 'AI Usage, Costs & Financial Controls'),
        h('p', {class: 'dataset'}, 'Real token usage, cost tracking, budget enforcement, and guardrails.')));
    if (!state.costs) {
      view.dataset.state = state.costsError ? 'error' : 'loading';
      fill(view, header, state.costsError ? errorCard(state.costsError, loadCosts) : loadingCard('Loading costs…'));
      if (!state.costsError) loadCosts();
      return;
    }
    view.dataset.state = 'ready';
    const costs = state.costs;
    const latest = costs.latest_run || null;
    const month = costs.month_to_date || {};
    const projection = costs.projection || {};
    const prices = costs.prices || {};
    const runs = Array.isArray(costs.runs) ? costs.runs : [];
    const assumptions = Array.isArray(costs.assumptions) ? costs.assumptions : [];
    const guardrails = Array.isArray(costs.guardrails) ? costs.guardrails : [];
    const audit = Array.isArray(costs.audit) ? costs.audit : [];
    fill(view,
      header,
      h('div', {class: 'stack'},
        h('section', {class: 'stat-grid', 'aria-label': 'Cost summary'},
          h('div', {class: 'card stat', dataset: {stat: 'latest'}},
            h('p', {class: 'stat-label'}, icon('receipt-text'), 'This run'),
            h('p', {class: 'stat-value'}, latest ? fmtUsd(latest.cost_usd) : '–'),
            h('p', {class: 'stat-sub'}, latest ? `${fmtInt(latest.calls)} model ${plural(latest.calls, 'call')} · ${fmtInt(latest.total_tokens)} tokens (${fmtInt(latest.cached_tokens)} cached) · ${fmtDuration(latest.elapsed_seconds)}` : 'No run yet.'),
            latest && latest.minutes_saved !== undefined ? h('p', {class: 'stat-value-pill'}, icon('clock'), `≈ ${fmtInt(latest.minutes_saved)} minutes of work prepared`) : null),
          h('div', {class: 'card stat', dataset: {stat: 'month'}},
            h('p', {class: 'stat-label'}, icon('calendar-range'), 'Month to date'),
            h('p', {class: 'stat-value'}, fmtUsd(month.cost_usd)),
            h('p', {class: 'stat-sub'}, `${fmtInt(month.runs)} ${plural(month.runs, 'run')} · ${fmtInt(month.calls)} model ${plural(month.calls, 'call')} · ${fmtInt(month.total_tokens)} tokens`)),
          h('div', {class: 'card stat', dataset: {stat: 'projection'}},
            h('p', {class: 'stat-label'}, icon('trending-up'), 'Monthly estimate'),
            h('p', {class: 'stat-value'}, fmtUsd(projection.total_usd)),
            h('p', {class: 'stat-sub'}, `AI ${fmtUsd(projection.ai_cost_usd)} + hosting ${fmtUsd(projection.hosting_usd)} · ${fmtInt(projection.runs_per_month)} mornings`),
            projection.note ? h('p', {class: 'stat-note'}, projection.note) : null)),
        h('div', {class: 'costs-grid'},
          h('div', {class: 'col'},
            h('section', {class: 'card', 'aria-labelledby': 'prices-title'},
              h('div', {class: 'card-head'},
                h('h2', {class: 'card-title', id: 'prices-title'}, icon('tag'), 'Model prices'),
                h('p', {class: 'card-sub'}, [prices.label, 'US dollars per 1M tokens'].filter(Boolean).join(' · '))),
              h('div', {class: 'prices'},
                priceItem(prices.input_per_million, 'Input'),
                priceItem(prices.cached_input_per_million, 'Cached input'),
                priceItem(prices.output_per_million, 'Output')),
              prices.source ? h('p', {class: 'source'}, icon('link'), `Source: ${prices.source}`) : null),
            h('section', {class: 'card', 'aria-labelledby': 'value-title'},
              h('div', {class: 'card-head'},
                h('h2', {class: 'card-title', id: 'value-title'}, icon('clock'), 'How we value the time'),
                h('p', {class: 'card-sub'}, 'Estimates to confirm with Finance.')),
              assumptions.length ? h('div', {class: 'table-wrap'}, h('table', {class: 'table'},
                h('thead', null, h('tr', null, h('th', null, 'Task'), h('th', null, 'Time'), h('th', null, 'Source'))),
                h('tbody', null, assumptions.map((item) => h('tr', null, h('td', null, item.label), h('td', {class: 'num'}, item.value), h('td', {class: 'muted'}, item.source)))))) : h('p', {class: 'muted'}, 'No assumptions recorded.'))),
          h('section', {class: 'card', 'aria-labelledby': 'guardrails-title'},
            h('div', {class: 'card-head'},
              h('h2', {class: 'card-title', id: 'guardrails-title'}, icon('shield-check'), 'Guardrails'),
              h('p', {class: 'card-sub'}, 'Enforced by the server on every run.')),
            guardrails.length ? h('ul', {class: 'guardrails'}, guardrails.map((rule) => h('li', null, icon('shield-check'), h('span', null, rule)))) : h('p', {class: 'muted'}, 'No guardrails listed.'))),
        h('section', {class: 'card', 'aria-labelledby': 'runs-title'},
          h('div', {class: 'card-head'}, h('h2', {class: 'card-title', id: 'runs-title'}, icon('history'), 'Recent runs')),
          runs.length ? h('div', {class: 'table-wrap'}, h('table', {class: 'table'},
            h('thead', null, h('tr', null, h('th', null, 'When'), h('th', {class: 'r'}, 'Model calls'), h('th', {class: 'r'}, 'Tokens'), h('th', {class: 'r'}, 'Cost'), h('th', {class: 'r'}, 'Time'), h('th', {class: 'r'}, 'Work prepared'))),
            h('tbody', null, runs.map((run) => h('tr', null,
              h('td', null, fmtDayTime(run.created_at) || run.run_id || ''),
              h('td', {class: 'r num'}, fmtInt(run.calls)),
              h('td', {class: 'r num'}, fmtInt(run.total_tokens)),
              h('td', {class: 'r num'}, fmtUsd(run.cost_usd)),
              h('td', {class: 'r num'}, fmtDuration(run.elapsed_seconds)),
              h('td', {class: 'r num'}, run.minutes_saved === undefined ? '–' : `≈ ${fmtInt(run.minutes_saved)} min`)))))) : h('p', {class: 'muted'}, 'No runs yet.')),
        h('section', {class: 'card', 'aria-labelledby': 'audit-title'},
          h('div', {class: 'card-head'},
            h('h2', {class: 'card-title', id: 'audit-title'}, icon('scroll-text'), 'Audit trail'),
            h('p', {class: 'card-sub'}, 'Every approval, run and sign-in is recorded.')),
          audit.length ? h('div', {class: 'table-wrap'}, h('table', {class: 'table'},
            h('thead', null, h('tr', null, h('th', null, 'When'), h('th', null, 'Who'), h('th', null, 'What'), h('th', null, 'Detail'))),
            h('tbody', null, audit.map((event) => h('tr', null,
              h('td', {class: 'num'}, fmtDayTime(event.at)),
              h('td', null, event.user || ''),
              h('td', null, EVENT_LABELS[event.event] || humanize(String(event.event || '').split('.').slice(-2).join(' '))),
              h('td', {class: 'muted'}, typeof event.detail === 'string' ? event.detail : '')))))) : h('p', {class: 'muted'}, 'No events yet.'))));
  }

  function priceItem(value, label) {
    return h('div', {class: 'price'}, h('p', {class: 'price-value'}, value === undefined || value === null ? '–' : '$' + value), h('p', {class: 'price-label'}, label));
  }

  /* ---------- Import email ---------- */
  let modalContext = null;

  function openEmailModal(trigger) {
    if (!canOperate()) return;
    closeOverlays();
    const full = state.extras.length >= MAX_EXTRAS;
    let parsed = null;
    let reading = false;

    const file = h('input', {id: 'email-file', type: 'file', accept: '.eml,message/rfc822', disabled: full});
    const sender = h('input', {id: 'email-sender', type: 'email', maxlength: '254', required: true, placeholder: 'customer@example.com'});
    const subject = h('input', {id: 'email-subject', type: 'text', maxlength: '300', autocomplete: 'off'});
    const body = h('textarea', {id: 'email-body', rows: '6', maxlength: String(BODY_MAX), placeholder: 'Paste the customer’s message, including the invoice or payment reference.'});
    const status = h('p', {class: 'field-hint', role: 'status'});
    const error = h('div', {id: 'email-error'});
    const add = h('button', {class: 'btn btn-secondary', type: 'button', id: 'email-add', disabled: full}, icon('plus'), 'Import');
    const run = h('button', {class: 'btn btn-primary', type: 'button', id: 'email-add-run', disabled: full || state.starting}, icon('play'), 'Import and run');

    const updateButtons = () => {
      const blocked = reading || state.extras.length >= MAX_EXTRAS;
      add.disabled = blocked;
      run.disabled = blocked || state.starting || Boolean(state.job && isActive(state.job));
      file.disabled = blocked;
    };

    file.addEventListener('change', async () => {
      const upload = file.files[0];
      error.replaceChildren();
      if (!upload) return;
      if (!/\.eml$/i.test(upload.name) || upload.size > EMAIL_FILE_MAX) {
        file.value = '';
        fill(error, inlineAlert('Choose an .eml file up to 1 MB, or paste the email below.'));
        return;
      }
      reading = true;
      updateButtons();
      status.textContent = 'Reading email file…';
      const form = new FormData();
      form.set('file', upload);
      try {
        parsed = await api('/collect/emails/parse', {body: form});
        sender.value = parsed.sender_email;
        subject.value = parsed.subject;
        body.value = parsed.body;
        status.textContent = 'Email loaded. Review the sender and message before importing.';
      } catch (problem) {
        file.value = '';
        status.textContent = '';
        if (problem.status !== 401) fill(error, inlineAlert(problem.message));
      } finally {
        reading = false;
        updateButtons();
      }
    });

    function submit(runAfter) {
      const email = {sender_email: sender.value.trim(), subject: subject.value.trim(), body: body.value.trim()};
      if (!sender.validity.valid || !/^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/.test(email.sender_email)) {
        fill(error, inlineAlert('Enter the sender’s email address.'));
        sender.focus();
        return;
      }
      if (!email.body) {
        fill(error, inlineAlert('Paste the message or upload an .eml file.'));
        body.focus();
        return;
      }
      if (parsed && Object.keys(email).every((key) => email[key] === parsed[key])) {
        email.internet_message_id = parsed.internet_message_id;
        email.sent_at = parsed.sent_at;
      }
      const duplicate = state.extras.some(({email: existing}) =>
        existing.sender_email.toLowerCase() === email.sender_email.toLowerCase() &&
        ((email.internet_message_id && existing.internet_message_id === email.internet_message_id) ||
          (existing.subject === email.subject && existing.body === email.body)));
      if (duplicate) {
        fill(error, inlineAlert('This email is already included in the run.'));
        return;
      }
      state.extras.push({id: crypto.randomUUID(), email});
      closeOverlays();
      if (runAfter) startRun();
      else {
        render();
        toast('Email imported. The morning run will review it.', 'good');
      }
    }

    add.addEventListener('click', () => submit(false));
    run.addEventListener('click', () => submit(true));

    const dialog = h('div', {class: 'modal', id: 'email-modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'email-title'},
      h('div', {class: 'modal-head'},
        h('div', null,
          h('h2', {class: 'modal-title', id: 'email-title'}, 'Import customer email'),
          h('p', {class: 'modal-sub'}, 'Upload an email file or paste the message below. Morning Collections reads the message as part of the run.')),
        h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: closeOverlays}, icon('x'))),
      full ? inlineAlert(`This run already includes ${MAX_EXTRAS} imported emails. Remove one to import another.`) : null,
      h('div', {class: 'field'}, h('label', {for: 'email-file'}, 'Email file'), file,
        h('p', {class: 'field-hint'}, '.eml · Up to 1 MB · Message text only'), status),
      h('div', {class: 'modal-grid'},
        h('div', {class: 'field'}, h('label', {for: 'email-sender'}, 'From'), sender),
        h('div', {class: 'field'}, h('label', {for: 'email-subject'}, 'Subject'), subject)),
      h('div', {class: 'field'}, h('label', {for: 'email-body'}, 'Message'), body),
      error,
      h('div', {class: 'modal-foot'},
        h('button', {class: 'btn btn-ghost', type: 'button', onclick: closeOverlays}, 'Cancel'),
        h('div', {class: 'action-row'}, add, run)));
    const wrap = h('div', {class: 'modal-wrap'}, dialog);
    wrap.addEventListener('mousedown', (event) => { if (event.target === wrap) closeOverlays(); });
    const scrim = h('div', {class: 'scrim'});
    document.body.append(scrim, wrap);
    modalContext = {wrap, scrim, trigger, dialog};
    updateButtons();
    requestAnimationFrame(() => (full ? dialog.querySelector('button') : file).focus());
  }

  /* ---------- Overlays ---------- */
  function closeOverlays() {
    if (modalContext) {
      const {wrap, scrim, trigger} = modalContext;
      modalContext = null;
      wrap.remove();
      scrim.remove();
      if (trigger && trigger.isConnected) trigger.focus();
    }
    if (askContext) {
      const {panel, scrim, trigger} = askContext;
      askContext = null;
      panel.remove();
      scrim.remove();
      if (trigger && trigger.isConnected) trigger.focus();
    }
  }

  function trapFocus(event) {
    const container = modalContext ? modalContext.dialog : askContext ? askContext.panel : null;
    if (!container) return;
    const focusable = [...container.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled])')]
      .filter((el) => el.offsetParent !== null || el.getClientRects().length);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    } else if (!container.contains(document.activeElement)) {
      event.preventDefault();
      first.focus();
    }
  }

  function onKeyDown(event) {
    if (event.key === 'Escape' && (modalContext || askContext)) {
      event.preventDefault();
      closeOverlays();
    } else if (event.key === 'Tab' && (modalContext || askContext)) {
      trapFocus(event);
    }
  }

  /* ---------- Boot ---------- */
  async function boot() {
    scanIcons();
    $('#login-form').addEventListener('submit', onLoginSubmit);
    $('#sign-out').addEventListener('click', signOut);
    window.addEventListener('hashchange', onHashChange);
    document.addEventListener('keydown', onKeyDown);
    try {
      const user = await api('/auth/me', {handle401: false});
      await enterApp(user);
    } catch (error) {
      showLogin(error.status === 401 ? '' : error.message);
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, {once: true});
  else boot();
})();
