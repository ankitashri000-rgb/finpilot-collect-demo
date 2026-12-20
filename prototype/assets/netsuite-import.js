'use strict';
let netsuiteImportBusy=false;
async function loadFilteredNetSuite(preview){
 if(netsuiteImportBusy)return;
 const form=document.getElementById('netsuite-filter-form');if(!form.checkValidity()){$('netsuite-filters').open=true;form.reportValidity();return;}
 const filters=Object.fromEntries([...new FormData(form)].filter(([,value])=>String(value).trim()));
 if(filters.currency)filters.currency=filters.currency.toUpperCase();filters.limit=Number(filters.limit);filters.preview=preview;
 if(filters.due_from&&filters.due_to&&filters.due_from>filters.due_to){notice('Due date from must be on or before due date to.',true);return;}
 if((filters.min_amount!==undefined||filters.max_amount!==undefined)&&!filters.currency){notice('Select a currency when filtering by open balance.',true);return;}
 const importUser=currentUser;netsuiteImportBusy=true;for(const id of ['import-netsuite','preview-netsuite'])$(id).disabled=true;
 $('netsuite-filter-summary').textContent='Reading NetSuite open invoices and applying filters…';
 try{
  const result=await api('/ingestion/netsuite',filters);if(currentUser!==importUser)return;
  const totals=Object.entries(result.totals_by_currency).map(([code,amount])=>money(amount,code)).join(' · ');
  const summary=`${preview?'Preview':'Import'}: ${result.count} selected of ${result.matched_count} matching open invoices (${result.scanned_count} read).${result.truncated?' Result limit reached; narrow filters to include the intended invoices.':''}${totals?' Selected balance: '+totals+'.':''}`;
  $('netsuite-filter-summary').textContent=summary;
  $('netsuite-preview').innerHTML=table(['Invoice','Customer','Due date','Currency','Open balance'],result.invoices.map(i=>[esc(i.invoice_number),esc(i.customer_name),esc(i.due_date),esc(i.currency),esc(money(i.amount_inr,i.currency))]),'No invoices match these filters.');
  if(preview){notice('Preview complete. No invoices were imported.');return;}
  if(!result.count){notice('No invoices matched. Saved records and staged feeds are unchanged.');return;}
  currentCurrency=result.invoices[0].currency;
  const staged=result.invoices.filter(i=>i.currency===currentCurrency);
  $('feed-ar').value=JSON.stringify(staged,null,2);
  $('feed-status-ar').textContent=`${staged.length} ${currentCurrency} invoices staged · ${result.source}`;
  notice(`${summary} ${staged.length} ${currentCurrency} invoices staged for reconciliation. Imports add/update matching records; other saved invoices are retained.`);
  await setCurrency(currentCurrency);
 }catch(error){if(currentUser!==importUser)return;$('netsuite-filter-summary').textContent='NetSuite request did not complete. Check the filters and connection.';notice(error.message,true);}
 finally{netsuiteImportBusy=false;for(const id of ['import-netsuite','preview-netsuite'])$(id).disabled=!operator();}
}
document.addEventListener('submit',event=>{if(event.target.id==='netsuite-filter-form'){event.preventDefault();void loadFilteredNetSuite(false);}});
document.addEventListener('click',event=>{if(event.target.closest('#preview-netsuite'))void loadFilteredNetSuite(true);});
document.addEventListener('reset',event=>{if(event.target.id==='netsuite-filter-form'){$('netsuite-preview').replaceChildren();$('netsuite-filter-summary').textContent='Filters reset. Saved records and staged feeds are unchanged.';}});

document.addEventListener('invalid',event=>{if(event.target.closest('#netsuite-filter-form'))$('netsuite-filters').open=true;},true);
