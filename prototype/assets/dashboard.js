'use strict';
const agingBands=[{key:'current',label:'Not due',min:0,max:0,color:'#10b981'},{key:'1',label:'1–30 Days',min:1,max:30,color:'#10b981'},{key:'31',label:'31–60 Days',min:31,max:60,color:'#f59e0b'},{key:'61',label:'61–90 Days',min:61,max:90,color:'#f43f5e'},{key:'91',label:'90+ Days',min:91,max:Infinity,color:'#9333ea'}];
function inAgingBand(invoice,key){const band=agingBands.find(b=>b.key===key);return !band||(days(invoice)>=band.min&&days(invoice)<=band.max);}
function renderDashboard(){
 const {invoices,proposals,disputes,totals}=workspace;
 const open=invoices.filter(i=>i.status!=='Settled');
 const overdue=new Set(open.filter(i=>days(i)>0).map(i=>i.customer_id));
 const pending=proposals.filter(p=>p.state==='pending');
 const suspense=proposals.filter(p=>p.state==='suspense');
 const holds=disputes.filter(d=>d.state==='open');
 $('kpi-total-ar').textContent=money(totals.outstanding);
 $('kpi-overdue-count').textContent=`${overdue.size} overdue account${overdue.size===1?'':'s'}`;
 $('kpi-bank-unallocated').textContent=money(totals.suspense);
 $('kpi-bank-deposits-count').textContent=`${suspense.length} suspense receipt${suspense.length===1?'':'s'}`;
 $('kpi-bank-deposits-ready').textContent=`${pending.length} ready for review`;
 $('kpi-cash-recovered').textContent=money(totals.posted_cash);
 $('kpi-settled-invoices-count').textContent=`${invoices.filter(i=>i.status==='Settled').length} invoices settled`;
 $('kpi-dso-val').textContent='— Days';$('kpi-dso-velocity').textContent='Period credit sales required';
 const total=open.reduce((sum,i)=>sum+Number(i.amount_inr),0);
 $('aging-chart').innerHTML=agingBands.map(b=>{const selected=open.filter(i=>inAgingBand(i,b.key));const amount=selected.reduce((sum,i)=>sum+Number(i.amount_inr),0);return `<button type="button" class="aging-bucket" data-aging="${b.key}" aria-label="Review ${esc(b.label)} invoices"><span class="flex justify-between gap-3"><span><span class="legend-dot" style="background:${b.color}"></span>${esc(b.label)}</span><strong>${esc(money(amount))}</strong></span><span class="aging-track"><span class="aging-fill" style="background:${b.color};width:${total?amount/total*100:0}%"></span></span><small>${selected.length} invoices</small></button>`;}).join('');
 const owners=[...new Set(invoices.map(i=>i.account_manager))].sort();const previous=$('ledger-owner').value;
 $('ledger-owner').innerHTML='<option value="">All owners</option>'+owners.map(name=>`<option value="${esc(name)}">${esc(name)}</option>`).join('');if(owners.includes(previous))$('ledger-owner').value=previous;
 $('sales-portfolio-list').innerHTML=owners.map((name,index)=>{const portfolio=open.filter(i=>i.account_manager===name);const amount=portfolio.reduce((sum,i)=>sum+Number(i.amount_inr),0);return `<button type="button" class="owner-card" data-owner="${esc(name)}"><span class="owner-avatar" style="background:${['#eef2ff','#ecfdf5','#fff7ed','#faf5ff'][index%4]}">${esc(name.split(/\s+/).map(w=>w[0]).join('').slice(0,2))}</span><span class="grow min-w-0"><strong>${esc(name)}</strong><small>${portfolio.length} open invoices · ${new Set(portfolio.map(i=>i.customer_id)).size} customers</small></span><strong>${esc(money(amount))}</strong></button>`;}).join('')||'<p class="empty">Import invoices to view owner portfolios.</p>';
 const disputed=new Set(holds.map(d=>d.invoice_id));const allocated=new Set(proposals.filter(p=>['pending','approved'].includes(p.state)).flatMap(p=>p.applied_invoices));
 const categories=[{label:'Finance Follow-up',color:'#3b82f6',count:0},{label:'Invoice Not Due',color:'#10b981',count:0},{label:'Escalated / 90+ Days',color:'#f59e0b',count:0},{label:'Active Disputes',color:'#ef4444',count:0},{label:'Remittance in Review',color:'#8b5cf6',count:0},{label:'Settled',color:'#64748b',count:0}];
 for(const i of invoices){const index=i.status==='Settled'?5:disputed.has(i.invoice_number)?3:allocated.has(i.invoice_number)?4:days(i)===0?1:days(i)>90?2:0;categories[index].count++;}
 let offset=0;const stops=categories.map(c=>{const start=offset;offset+=invoices.length?c.count/invoices.length*100:0;return `${c.color} ${start}% ${offset}%`;});
 $('dispute-breakdown').innerHTML=`<div class="donut-layout"><div class="donut" role="img" aria-label="${esc(categories.map(c=>`${c.label}: ${c.count}`).join(', '))}" style="background:${invoices.length?'conic-gradient('+stops.join(',')+')':'#f1f5f9'}"><div><strong>${invoices.length}</strong><small>Invoices</small></div></div><div class="donut-legend">${categories.map(c=>`<div><span><span class="legend-dot" style="background:${c.color}"></span>${esc(c.label)}</span><strong>${c.count}</strong></div>`).join('')}</div></div><p class="muted mt-4">Each invoice appears in one category. Suspense receipts: ${suspense.length}.</p>`;
 $('review-metrics').innerHTML=[['Awaiting review','pending'],['Approved, not posted','approved'],['Suspense receipts','suspense'],['Unconfirmed postings','posting_failed']].map(([label,state])=>`<div class="flex justify-between border-b border-slate-100 py-3 text-sm"><span>${esc(label)}</span><strong>${proposals.filter(p=>p.state===state).length}</strong></div>`).join('');
 $('collection-holds').textContent=`${holds.length} open collection hold${holds.length===1?'':'s'}`;
}
document.addEventListener('click',event=>{
 const view=event.target.closest('[data-executive-view]');if(view){document.querySelectorAll('[data-executive-view]').forEach(button=>{const selected=button===view;button.classList.toggle('active',selected);button.setAttribute('aria-pressed',String(selected));});$('executive-aging').hidden=view.dataset.executiveView!=='aging';$('executive-dso').hidden=view.dataset.executiveView!=='dso';}
 const aging=event.target.closest('[data-aging]');const owner=event.target.closest('[data-owner]');const all=event.target.closest('[data-show-ledger]');if(aging||owner||all){$('ledger-aging').value=aging?.dataset.aging||'all';$('ledger-owner').value=owner?.dataset.owner||'';$('ledger-search').value='';switchTab('tab-ledger');renderLedger();}
});
document.addEventListener('change',event=>{if(['ledger-aging','ledger-owner'].includes(event.target.id))renderLedger();});
document.addEventListener('click',event=>{if(event.target.closest('#clear-ledger-filters')){$('ledger-aging').value='all';$('ledger-owner').value='';$('ledger-search').value='';renderLedger();}});
