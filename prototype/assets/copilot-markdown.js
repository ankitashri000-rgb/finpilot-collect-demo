'use strict';
// A deliberately limited Markdown renderer: all content enters through text nodes.
// No HTML parsing, image loading, styles or model-supplied event handlers are allowed.
function copilotInline(parent,text){
 const pattern=/(`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__|\*[^*\n]+\*|\[[^\]\n]+\]\([^\s)]+\))/g;
 let start=0;
 for(const match of text.matchAll(pattern)){
  parent.append(document.createTextNode(text.slice(start,match.index)));
  const token=match[0];let element;
  if(token.startsWith('`')){element=document.createElement('code');element.textContent=token.slice(1,-1);}
  else if(token.startsWith('**')||token.startsWith('__')){element=document.createElement('strong');element.textContent=token.slice(2,-2);}
  else if(token.startsWith('*')){element=document.createElement('em');element.textContent=token.slice(1,-1);}
  else{
   const link=token.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
   try{const url=new URL(link[2]);if(!['https:','http:'].includes(url.protocol))throw new Error();element=document.createElement('a');element.href=url.href;element.target='_blank';element.rel='noopener noreferrer';element.textContent=link[1];}
   catch{element=document.createTextNode(link[1]+' ('+link[2]+')');}
  }
  parent.append(element);start=match.index+token.length;
 }
 parent.append(document.createTextNode(text.slice(start)));
}
function renderCopilotMarkdown(target,value){
 target.replaceChildren();target.classList.add('chat-markdown');
 const lines=String(value).replace(/\r\n?/g,'\n').split('\n');let paragraph=null,list=null,listType=null;
 const cells=line=>line.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(s=>s.trim());
 const reset=()=>{paragraph=null;list=null;listType=null;};
 for(let i=0;i<lines.length;i++){
  const line=lines[i];
  if(!line.trim()){reset();continue;}
  if(/^\s*```/.test(line)){
   reset();const pre=document.createElement('pre'),code=document.createElement('code'),content=[];
   while(++i<lines.length&&!/^\s*```/.test(lines[i]))content.push(lines[i]);
   code.textContent=content.join('\n');pre.append(code);target.append(pre);continue;
  }
  if(line.includes('|')&&i+1<lines.length&&/^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(lines[i+1])){
   reset();const wrap=document.createElement('div'),table=document.createElement('table'),head=document.createElement('thead'),body=document.createElement('tbody'),row=document.createElement('tr');wrap.className='chat-table';
   for(const cell of cells(line)){const th=document.createElement('th');copilotInline(th,cell);row.append(th);}head.append(row);table.append(head);i++;
   while(i+1<lines.length&&lines[i+1].includes('|')&&lines[i+1].trim()){
    const tr=document.createElement('tr');for(const cell of cells(lines[++i])){const td=document.createElement('td');copilotInline(td,cell);tr.append(td);}body.append(tr);
   }
   table.append(body);wrap.append(table);target.append(wrap);continue;
  }
  const heading=line.match(/^\s{0,3}#{1,6}\s+(.+?)(?:\s+#+)?$/);
  if(heading){reset();const h=document.createElement('h3');copilotInline(h,heading[1]);target.append(h);continue;}
  const item=line.match(/^\s*(?:([-+*])|\d+[.)])\s+(.+)$/);
  if(item){paragraph=null;const type=item[1]?'ul':'ol';if(!list||type!==listType){list=document.createElement(type);listType=type;target.append(list);}const li=document.createElement('li');copilotInline(li,item[2]);list.append(li);continue;}
  list=null;listType=null;
  if(/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(line)){reset();target.append(document.createElement('hr'));continue;}
  if(!paragraph){paragraph=document.createElement('p');target.append(paragraph);}else paragraph.append(document.createElement('br'));
  copilotInline(paragraph,line.replace(/^>\s?/,''));
 }
}
