'use strict';

const treasuryForm = $('treasury-form');
const treasuryButton = treasuryForm.querySelector('button');
let treasuryRequest;

window.resetTreasury = () => {
  treasuryRequest?.abort();
  treasuryRequest = null;
  treasuryForm.reset();
  treasuryButton.disabled = false;
  $('treasury-results').hidden = true;
  $('treasury-status').textContent = '';
  for (const id of ['treasury-metrics', 'treasury-answer', 'treasury-forecast', 'treasury-evidence']) {
    $(id).replaceChildren();
  }
};

treasuryForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const request = new AbortController();
  treasuryRequest = request;
  treasuryButton.disabled = true;
  $('treasury-results').hidden = true;
  $('treasury-status').textContent = 'Checking the bank snapshot, expected collection and vendor bill due date…';
  const timeout = setTimeout(() => request.abort(), 180_000);
  try {
    const briefing = await api('/treasury/briefing', {
      delay_days: $('treasury-delay').valueAsNumber,
    }, 'POST', {signal: request.signal});
    if (treasuryRequest !== request) return;
    const {scenario, projections} = briefing;
    const amount = (value) => esc(money(value, scenario.currency));
    const {on_time: onTime, delayed} = projections;
    const shortfall = Number(delayed.buffer_shortfall) > 0;
    $('treasury-metrics').innerHTML = `
      <div><span>Minimum cash buffer</span><strong>${amount(scenario.cash_floor)}</strong></div>
      <div><span>On-time cash low</span><strong>${amount(onTime.lowest_cash)}</strong></div>
      <div><span>Delayed cash low · Day ${esc(delayed.lowest_day)}</span><strong class="${shortfall ? 'shortfall' : ''}">${amount(delayed.lowest_cash)}</strong></div>
      <div><span>Extra cash needed if late</span><strong class="${shortfall ? 'shortfall' : ''}">${amount(delayed.buffer_shortfall)}</strong></div>`;
    $('treasury-answer').textContent = briefing.answer.replace(/\*\*|`/g, '');
    $('treasury-forecast').innerHTML = table(
      ['Day', 'On-time close', 'Delayed close', 'Delayed cash low'],
      onTime.daily.map((row, index) => [
        esc(row.day), amount(row.closing_cash), amount(delayed.daily[index].closing_cash),
        amount(delayed.daily[index].low_cash),
      ]),
    );
    $('treasury-evidence').innerHTML = `
      <p>Opening bank cash ${amount(scenario.opening_cash)} · ${esc(scenario.bank_snapshot_id)}</p>
      <p>Expected collection ${amount(scenario.collection.amount)} · Day ${esc(scenario.collection.day)} · ${esc(scenario.collection.id)}</p>
      <p>Vendor bill ${amount(scenario.supplier.amount)} · Due on day ${esc(scenario.supplier.day)} · Sample accounts payable record ${esc(scenario.supplier.id)}</p>
      <ol>${briefing.trace.map((step) => `<li>${esc(step.replaceAll('_', ' '))}</li>`).join('')}</ol>
      <p>Run ${esc(briefing.run_id)}</p>`;
    $('treasury-status').textContent = 'Synthetic scenario. Controller decision required.';
    $('treasury-results').hidden = false;
  } catch (error) {
    if (treasuryRequest === request) $('treasury-status').textContent = error.message;
  } finally {
    clearTimeout(timeout);
    if (treasuryRequest === request) {
      treasuryRequest = null;
      treasuryButton.disabled = false;
    }
  }
});
