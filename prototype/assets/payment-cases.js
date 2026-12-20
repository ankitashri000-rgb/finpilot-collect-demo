'use strict';

let paymentCase = null;
let paymentBusy = false;
let paymentSession = 0;
const documentKinds = ['agreement', 'invoice'];

function paymentStatus(message, failed = false) {
  const status = $('payment-status');
  status.textContent = message;
  status.classList.toggle('error', failed);
}

function resetPaymentInputs() {
  for (const id of ['payment-documents', 'payment-bank-document', 'payment-decision-form']) $(id).reset();
}

const receiptLabels = {
  forecast: 'Forecast',
  pending_confirmation: 'Pending confirmation',
  bank_confirmed: 'Bank-confirmed',
};

window.resetPaymentCases = () => {
  paymentSession += 1;
  paymentCase = null;
  paymentBusy = false;
  $('payment-case').hidden = true;
  $('payment-empty').hidden = false;
  $('payment-workspace-feedback').append($('payment-status'));
  paymentStatus('');
  $('payment-create').disabled = false;
  $('payment-list').replaceChildren();
  resetPaymentInputs();
};

const paymentPath = () => '/payment-cases/' + paymentCase.case.id;
const paymentCurrent = (kind) => paymentCase.evidence.findLast((row) => row.kind === kind);
const paymentRun = (kind) => paymentCase.runs.findLast((run) =>
  run.kind === kind && run.version === paymentCase.case.version
);
const completePaymentRun = (kind) => {
  const run = paymentRun(kind);
  return run?.state === 'complete' ? run : null;
};

function paymentDownload(kind, record, label, format = 'json') {
  return record ? `<a href="/api/v1${paymentPath()}/downloads/${kind}/${encodeURIComponent(record.id)}?format=${format}" download>${esc(label)}</a>` : '';
}

async function refreshPaymentQueue() {
  const session = paymentSession;
  const rows = await api('/payment-cases');
  if (session !== paymentSession) return;
  $('payment-list').innerHTML = rows.length ? rows.map((row) =>
    `<button type="button" class="secondary" data-payment-id="${esc(row.id)}" aria-current="${row.id === paymentCase?.case.id}">Case ${esc(row.id.slice(0, 6))} · ${esc(row.status)}</button>`
  ).join('') : '<p class="muted mt-2">No payment cases yet.</p>';
}

function renderPaymentCase() {
  if (!paymentCase) return;
  const {case: currentCase, cash_snapshot: cash, runs, decisions} = paymentCase;
  const extractionRun = completePaymentRun('extract');
  const analysisRun = completePaymentRun('analyze');
  const extract = extractionRun?.payload;
  const analysis = analysisRun?.payload;
  const verified = paymentCurrent('verified_terms');
  const documents = documentKinds.map(paymentCurrent);
  const selectedDocuments = documentKinds.map((kind) => $('payment-documents').elements[kind].files[0]);
  const bankSelected = $('payment-bank-document').elements.receipt.files.length > 0;
  const awaitingUpload = selectedDocuments.some(Boolean);
  const validTerms = verified && documents.every((doc) => doc && verified.documents[doc.kind] === doc.id);
  const receipt = paymentCurrent('receipt');
  const receiptStatus = receipt ? (receipt.status === 'settled' ? 'bank_confirmed' : 'pending_confirmation') : 'forecast';
  const calc = analysis?.calculation;
  const closed = currentCase.status === 'approved';
  const format = (value) => money(value, 'INR');
  const approvalEligible = !!(calc?.eligible && !closed);
  const recommendation = closed ? 'Approval recorded' : calc ? (calc.eligible ? 'Eligible for controller approval' : 'Hold supplier payment') : 'Review supplier payment';
  $('payment-case').hidden = false;
  $('payment-empty').hidden = true;
  $('payment-recommendation').textContent = recommendation;
  $('payment-receipt-status').textContent = receiptLabels[receiptStatus];
  $('payment-summary-reason').textContent = calc?.reasons.join(' ') || (calc?.eligible ?
    'The matched receipt cleared before the due date and the cash buffer is covered.' :
    (validTerms ? 'The latest evidence is ready for a fresh cash analysis.' :
      'Verify the agreement and invoice, then analyze the current evidence.'));
  $('payment-explanation').textContent = (analysis?.explanation || '').replace(/\*\*|`/g, '');
  const lines = calc ? [
    ['Opening cash', calc.opening_cash],
    ['Expected customer receipt', calc.expected_receipt],
    ['Receipt counted as available', calc.receipt_counted],
    ['Supplier payment', -Number(calc.supplier_payment)],
    ['Cash after payment', calc.closing_cash],
    ['Minimum cash buffer', calc.minimum_buffer],
    [Number(calc.buffer_impact) < 0 ? 'Buffer shortfall' : 'Buffer headroom', Math.abs(Number(calc.buffer_impact))],
  ] : [];
  $('payment-calculation').innerHTML = lines.length ?
    `<table aria-label="Cash calculation"><tbody>${lines.map(([label, value]) =>
      `<tr><th scope="row">${esc(label)}</th><td>${esc(format(value))}</td></tr>`).join('')}</tbody></table>` : '';
  $('payment-source').textContent = `Synthetic bank snapshot ${cash.bank_snapshot_id} · Expected ${format(cash.forecast.amount)} on ${cash.forecast.expected_date} · ${cash.forecast.reference}${receipt ? ' · ' + receipt.transaction_id : ''}`;
  const citationSource = validTerms ? verified : extract;
  $('payment-citations').innerHTML = [
    ...(citationSource?.terms ? [`<p><strong>Due ${esc(citationSource.terms.due_date)}</strong> · ${esc(format(citationSource.terms.amount))}</p>`] : []),
    ...Object.entries(citationSource?.citations || {}).map(([field, citation]) => `<details><summary>${esc(field.replaceAll('_', ' '))} · ${esc(citation.value)}</summary><blockquote>${esc(citation.quote)}</blockquote><small>${esc(citation.location_type)} ${esc(citation.location)} · ${esc(citation.source_id)}</small></details>`),
    ...(extract?.issues || []).map((issue) => `<p class="error">${esc(issue)}</p>`),
  ].join('');
  $('payment-verify').hidden = !extract?.terms || validTerms || closed;
  $('payment-verify').disabled = paymentBusy;
  $('payment-extract').disabled = paymentBusy || awaitingUpload || !documents.every(Boolean) || !!validTerms || closed;
  documentKinds.forEach((kind, index) => {
    const saved = documents[index];
    const selected = selectedDocuments[index];
    const state = $(`payment-${kind}-status`);
    state.textContent = selected
      ? `Selected: ${selected.name} · click Upload documents to save${saved ? ` (currently saved: ${saved.filename})` : ''}.`
      : saved ? `Uploaded: ${saved.filename}` : 'Awaiting file';
    state.dataset.saved = String(!!saved && !selected);
  });
  documentKinds.forEach((kind, index) => {
    $(`payment-${kind}-download`).innerHTML = paymentDownload(
      'evidence', documents[index], `Download ${kind} source text JSON`
    );
  });
  const lastExtraction = extractionRun || (validTerms && runs.find((run) => run.id === verified.run_id));
  $('payment-terms-download').innerHTML =
    paymentDownload('runs', lastExtraction, 'Download extracted fields CSV', 'csv') +
    paymentDownload('runs', lastExtraction, 'Download extraction JSON') +
    paymentDownload('evidence', validTerms ? verified : null, 'Download verified terms JSON');
  $('payment-analysis-download').innerHTML =
    paymentDownload('evidence', receipt, 'Download bank receipt JSON') +
    paymentDownload('runs', analysisRun, 'Download analysis JSON');
  const docNext = closed ? '' : awaitingUpload ? 'Click Upload documents to save the selected files.' :
    validTerms ? 'Terms verified. Run payment analysis in the next section.' :
    extract?.terms ? 'Review the cited terms, then click Verify extracted terms.' :
    extract?.issues?.length ? 'Review the listed issues. Upload corrected documents, then extract the terms again.' :
    documents.every(Boolean) ? 'Both documents uploaded. Click Extract contractual terms.' :
    'Upload both the agreement and invoice to enable extraction.';
  $('payment-document-next').textContent = docNext;
  $('payment-analysis-next').textContent = closed ? '' : !validTerms ?
    'Verify the extracted supplier terms to enable payment analysis.' : bankSelected ?
    'Click Import receipt to save the selected CSV. Then run payment analysis.' : receipt && !calc ?
    'Bank receipt saved. Run a fresh payment analysis to use it.' : !receipt ?
    'Run payment analysis with the forecast receipt. Import bank confirmation when it is available.' :
    'The analysis uses the current bank receipt.';
  $('payment-decision-next').textContent = closed || !canReview() ? '' : !calc ?
    'Complete a payment analysis to record a decision.' : calc.eligible ?
    'Enter a reason to record the controller’s approval.' :
    'You can record a hold. Approval requires verified cash before payment and enough cash to meet the buffer.';
  $('payment-analyze').disabled = paymentBusy || !validTerms || closed;
  $('payment-hold').disabled = paymentBusy || !calc || closed || decisions.some((record) =>
    record.run_id === completePaymentRun('analyze')?.id && record.action === 'hold'
  );
  $('payment-upload').disabled = paymentBusy || !awaitingUpload || closed;
  $('payment-import').disabled = paymentBusy || !bankSelected || closed;
  $('payment-approve').disabled = paymentBusy || !approvalEligible;
  $('payment-decision-form').hidden = !canReview() || closed;
  for (const id of ['payment-documents', 'payment-bank-document']) {
    for (const input of $(id).querySelectorAll('button:not(#payment-extract, #payment-upload, #payment-import), input')) {
      input.disabled = paymentBusy || closed;
    }
  }
  $('payment-decisions').innerHTML = decisions.map((decision) =>
    `<p><strong>${esc(decision.action === 'approve' ? 'Approval' : 'Hold')}</strong> · ${esc(decision.actor)} · ${esc(new Date(decision.decided_at).toLocaleString())} — ${esc(decision.payload.reason)}</p>
    <div class="payment-downloads">${paymentDownload('decisions', decision, decision.action === 'approve' ? 'Download approval JSON' : 'Download hold decision JSON')}</div>`
  ).join('');
  $('payment-export').href = '/api/v1' + paymentPath() + '/export';
  $('payment-trace').innerHTML = runs.length ? [...runs].reverse().map((run) =>
    `<details><summary>${esc(run.kind)} · ${esc(run.state)} · version ${esc(run.version)}</summary>${
      run.payload.error ? `<p class="error">${esc(run.payload.error)}</p>` : ''
    }${['complete', 'failed'].includes(run.state) ? `<div class="payment-downloads">${paymentDownload('runs', run, run.kind === 'analyze' ? 'Download this analysis JSON' : 'Download this extraction JSON')}</div>` : ''
    }${(run.payload.trace || []).map((step) =>
      `<details><summary>${esc(step.tool)} · ${esc(step.status)} · ${esc(step.duration_ms)} ms</summary><pre>${esc(JSON.stringify(step, null, 2))}</pre></details>`
    ).join('')}</details>`
  ).join('') : '<p class="muted">Agent activity appears after the first run.</p>';
}

async function paymentAction(work, section = 'workspace', starting = '') {
  if (paymentBusy) return;
  const session = paymentSession;
  paymentBusy = true;
  $('payment-create').disabled = true;
  $(`payment-${section}-feedback`).append($('payment-status'));
  paymentStatus(starting);
  renderPaymentCase();
  try {
    await work(session);
    if (session === paymentSession && paymentCase) {
      const refreshed = await api(paymentPath());
      if (session === paymentSession) {
        paymentCase = refreshed;
        await refreshPaymentQueue();
      }
    }
  } catch (error) {
    if (session === paymentSession) {
      paymentStatus(error.message, true);
      if (paymentCase) {
        const refreshed = await api(paymentPath()).catch(() => null);
        if (refreshed && session === paymentSession) paymentCase = refreshed;
      }
    }
  } finally {
    if (session === paymentSession) {
      paymentBusy = false;
      $('payment-create').disabled = false;
      renderPaymentCase();
    }
  }
}

$('nav-tab-payments').addEventListener('click', () => {
  switchTab('tab-payments');
  refreshPaymentQueue().catch((error) => {
    $('payment-workspace-feedback').append($('payment-status'));
    paymentStatus(error.message, true);
  });
});
$('payment-create').addEventListener('click', () => paymentAction(async (session) => {
  const created = await api('/payment-cases', {});
  if (session === paymentSession) {
    paymentCase = created;
    resetPaymentInputs();
  }
}));
$('payment-list').addEventListener('click', (event) => {
  const button = event.target.closest('[data-payment-id]');
  if (button) paymentAction(async (session) => {
    const selected = await api('/payment-cases/' + button.dataset.paymentId);
    if (session === paymentSession && selected.case.id !== paymentCase?.case.id) {
      paymentCase = selected;
      resetPaymentInputs();
    }
  });
});

async function sendPaymentFile(path, file, kind) {
  const form = new FormData();
  form.set('file', file);
  form.set('version', paymentCase.case.version);
  if (kind) form.set('kind', kind);
  const activeCase = paymentCase;
  const result = await api(paymentPath() + path, form);
  if (paymentCase === activeCase) paymentCase.case.version = result.version;
}

async function syntheticPaymentFile(name) {
  const response = await fetch('/assets/payment-demo/' + name);
  if (!response.ok) throw new Error('The sample file could not be loaded.');
  return new File([await response.blob()], name);
}

$('payment-documents').addEventListener('submit', (event) => {
  event.preventDefault();
  const selected = documentKinds.map((kind) => event.target.elements[kind]);
  const files = selected.map((input) => input.files[0]);
  paymentAction(async (session) => {
    for (const [index, file] of files.entries()) {
      if (!file || session !== paymentSession) continue;
      await sendPaymentFile('/documents', file, documentKinds[index]);
      if (session === paymentSession) selected[index].value = '';
    }
    if (session === paymentSession) paymentStatus('Selected documents uploaded.');
  }, 'document', 'Uploading documents…');
});
$('payment-documents').addEventListener('change', renderPaymentCase);
$('payment-bank-document').addEventListener('change', renderPaymentCase);
$('payment-demo-documents').addEventListener('click', () => paymentAction(async (session) => {
  for (const kind of documentKinds) {
    const file = await syntheticPaymentFile(`supplier-${kind}.pdf`);
    if (session !== paymentSession) return;
    await sendPaymentFile('/documents', file, kind);
    if (session === paymentSession) $('payment-documents').elements[kind].value = '';
  }
  if (session === paymentSession) paymentStatus('Sample agreement and invoice uploaded.');
}, 'document', 'Uploading sample documents…'));
$('payment-bank-document').addEventListener('submit', (event) => {
  event.preventDefault();
  const input = event.target.elements.receipt;
  const file = input.files[0];
  paymentAction(async (session) => {
    await sendPaymentFile('/receipts', file);
    if (session === paymentSession) {
      input.value = '';
      paymentStatus('Bank receipt imported.');
    }
  }, 'analysis', 'Importing bank receipt…');
});
$('payment-demo-receipt').addEventListener('click', () => paymentAction(async (session) => {
  const file = await syntheticPaymentFile('bank-confirmation.csv');
  if (session !== paymentSession) return;
  await sendPaymentFile('/receipts', file);
  if (session === paymentSession) {
    $('payment-bank-document').reset();
    paymentStatus('Sample bank receipt imported.');
  }
}, 'analysis', 'Importing sample bank confirmation…'));

async function runPaymentAgent(kind, session) {
  let run = await api(paymentPath() + '/' + kind, {version: paymentCase.case.version});
  while (session === paymentSession && ['queued', 'running'].includes(run.state)) {
    const trace = run.payload.trace || [];
    paymentStatus(trace.length
      ? `Agent running · ${trace.map((step) => step.tool).join(' → ')}`
      : 'Waiting for Azure AI…');
    await new Promise((resolve) => setTimeout(resolve, 1250));
    if (session === paymentSession) run = await api(paymentPath() + '/runs/' + run.id);
  }
  if (session === paymentSession) {
    paymentStatus(run.state === 'complete' ? 'Agent run completed.' : run.payload.error, run.state === 'failed');
  }
}

$('payment-extract').addEventListener('click', () => paymentAction((session) => runPaymentAgent('extract', session), 'document', 'Starting document extraction…'));
$('payment-analyze').addEventListener('click', () => paymentAction((session) => runPaymentAgent('analyze', session), 'analysis', 'Starting payment analysis…'));
$('payment-verify').addEventListener('click', () => paymentAction(async () => {
  await api(paymentPath() + '/verify-terms', {
    version: paymentCase.case.version, run_id: completePaymentRun('extract').id,
  });
  paymentStatus('Supplier terms verified.');
}, 'document', 'Saving verified terms…'));
$('payment-decision-form').addEventListener('submit', (event) => {
  event.preventDefault();
  paymentAction(async () => {
    await api(paymentPath() + '/decisions', {
      version: paymentCase.case.version, run_id: completePaymentRun('analyze').id,
      action: event.submitter.value, reason: $('payment-reason').value,
    });
    $('payment-reason').value = '';
    paymentStatus('Controller decision recorded.');
  }, 'decision', 'Saving controller decision…');
});
