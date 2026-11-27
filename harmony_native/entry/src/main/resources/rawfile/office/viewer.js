/* Offline, bounded original-layout preview. No formula, macro or link execution. */
(() => {
  'use strict';
  const page = document.getElementById('page'), status = document.getElementById('status');
  const caption = document.getElementById('caption');
  let kind='', workbook=null, presentation=null, slides=[], pages=[], current=0, zoom=1, terms=[], ready=false;
  const MAX_ROWS=60, MAX_COLS=48;
  const palette=['FFFFFF','000000','E7E6E6','44546A','4472C4','ED7D31','A5A5A5','FFC000','5B9BD5','70AD47'];
  function color(value, fallback='#111111') {
    if (!value) return fallback;
    let rgb=value.argb ? value.argb.slice(-6) : palette[value.theme];
    if(!/^[0-9a-f]{6}$/i.test(rgb||'')) return fallback;
    if(value.tint) rgb=rgb.match(/../g).map(v=>{
      const n=parseInt(v,16),t=value.tint;
      return Math.round(t<0?n*(1+t):n+(255-n)*t).toString(16).padStart(2,'0');
    }).join('');
    return '#'+rgb;
  }
  function column(n) {let result='';for(;n;n=Math.floor((n-1)/26))result=String.fromCharCode(65+(n-1)%26)+result;return result;}
  function address(s) {const m=s.match(/^([A-Z]+)(\d+)$/);if(!m)return null;return {r:+m[2],c:[...m[1]].reduce((v,ch)=>v*26+ch.charCodeAt(0)-64,0)};}
  function text(cell) {
    const value=cell.value;
    if(value==null)return '';
    if(value instanceof Date)return new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',timeZone:'UTC'}).format(value);
    if(typeof value==='object') {
      if(value.richText)return value.richText.map(run=>run.text).join('');
      if(value.formula || value.sharedFormula)return value.result==null?'':String(value.result);
      if(value.error)return value.error;
      if(value.text!=null)return String(value.text);
    }
    if(typeof value==='number') {
      const format=cell.numFmt||'';
      const decimal=(format.match(/\.([0#]+)/)||[])[1];
      if(format.includes('%')) return new Intl.NumberFormat('zh-CN',{style:'percent',minimumFractionDigits:decimal?decimal.replace(/#/g,'').length:0,maximumFractionDigits:decimal?decimal.length:0}).format(value);
      if(decimal || /#,##/.test(format))return new Intl.NumberFormat('zh-CN',{useGrouping:/#,##/.test(format),minimumFractionDigits:decimal?decimal.replace(/#/g,'').length:0,maximumFractionDigits:decimal?Math.min(12,decimal.length):0}).format(value);
    }
    return String(value);
  }
  function styleCell(td,cell) {
    const font=cell.font||{},align=cell.alignment||{},fill=cell.fill||{};
    td.style.fontFamily=font.name||'HarmonyOS Sans SC, sans-serif';
    td.style.fontSize=Math.max(6,Math.min(144,font.size||11))*4/3+'px';
    td.style.fontWeight=font.bold?'bold':'normal';td.style.fontStyle=font.italic?'italic':'normal';
    td.style.textDecoration=[font.underline?'underline':'',font.strike?'line-through':''].join(' ');
    td.style.color=color(font.color);
    if(fill.type==='pattern' && fill.pattern==='solid')td.style.backgroundColor=color(fill.fgColor,'#ffffff');
    td.style.textAlign=align.horizontal==='centerContinuous'?'center':align.horizontal|| (typeof cell.value==='number'?'right':'left');
    td.style.verticalAlign=align.vertical==='middle'?'middle':align.vertical||'bottom';
    td.style.whiteSpace=align.wrapText?'pre-wrap':'pre';
    for(const side of ['top','right','bottom','left']) {
      const border=cell.border?.[side];if(!border?.style)continue;
      const weight=/medium|thick|double/i.test(border.style)?2:1;
      const type=/dash/i.test(border.style)?'dashed':/dot|hair/i.test(border.style)?'dotted':border.style==='double'?'double':'solid';
      td.style['border'+side[0].toUpperCase()+side.slice(1)]=weight+'px '+type+' '+color(border.color,'#111111');
    }
  }
  function publish() {document.title='HCS_PAGE:'+ (current+1)+':'+pages.length;}
  function fit() {
    const natural=+(page.dataset.width||1),available=Math.max(100,document.documentElement.clientWidth-16);
    page.style.zoom=String(Math.min(1,available/natural)*zoom);
  }
  function highlight() {
    if(!ready||!terms.length)return;
    const walker=document.createTreeWalker(page,NodeFilter.SHOW_TEXT);const nodes=[];
    while(walker.nextNode())if(walker.currentNode.nodeValue.trim())nodes.push(walker.currentNode);
    const keys=terms.filter(t=>typeof t==='string'&&t.length>=2).slice(0,20).sort((a,b)=>b.length-a.length);
    for(const node of nodes){
      if(node.parentElement.closest('mark'))continue;
      const value=node.nodeValue,lower=value.toLowerCase(),hits=[];
      for(const key of keys){let start=0;while(start<value.length){const at=lower.indexOf(key.toLowerCase(),start);if(at<0)break;hits.push({at,len:key.length});start=at+key.length;}}
      if(!hits.length)continue;hits.sort((a,b)=>a.at-b.at||b.len-a.len);let offset=0;const frag=document.createDocumentFragment();
      for(const h of hits){if(h.at<offset)continue;frag.append(document.createTextNode(value.slice(offset,h.at)));const mark=document.createElement('mark');mark.className='hcs-hit';mark.textContent=value.slice(h.at,h.at+h.len);frag.append(mark);offset=h.at+h.len;}
      frag.append(document.createTextNode(value.slice(offset)));node.replaceWith(frag);
    }
  }
  function spreadsheet(descriptor) {
    const sheet=workbook.getWorksheet(descriptor.sheet),r0=descriptor.r,c0=descriptor.c;
    const r1=Math.min(sheet.rowCount,r0+MAX_ROWS-1),c1=Math.min(Math.max(1,sheet.columnCount),c0+MAX_COLS-1);
    const widths=new Map();let width=42;
    const table=document.createElement('table'),colgroup=document.createElement('colgroup');
    const indexCol=document.createElement('col');indexCol.style.width='42px';colgroup.append(indexCol);
    for(let c=c0;c<=c1;c++){const col=sheet.getColumn(c),w=col.hidden?0:Math.max(20,(col.width||8.43)*7+5);widths.set(c,w);width+=w;const element=document.createElement('col');element.style.width=w+'px';colgroup.append(element);}
    table.append(colgroup);const header=document.createElement('tr');header.style.height='22px';header.append(document.createElement('th'));
    for(let c=c0;c<=c1;c++){const th=document.createElement('th');th.textContent=column(c);header.append(th);}table.append(header);
    const merges=(sheet.model.merges||[]).map(range=>range.split(':').map(address)).filter(pair=>pair[0]&&pair[1]);
    for(let r=r0;r<=Math.max(r0,r1);r++){
      const row=sheet.getRow(r),tr=document.createElement('tr');if(row.hidden)tr.style.display='none';
      tr.style.height=(row.height||sheet.properties.defaultRowHeight||15)*4/3+'px';
      const label=document.createElement('th');label.textContent=r;tr.append(label);
      for(let c=c0;c<=c1;c++){
        const merge=merges.find(([a,b])=>r>=a.r&&r<=b.r&&c>=a.c&&c<=b.c);
        if(merge && (r!==Math.max(r0,merge[0].r)||c!==Math.max(c0,merge[0].c)))continue;
        const cell=sheet.getCell(merge?merge[0].r:r,merge?merge[0].c:c),td=document.createElement('td');
        if(merge){td.rowSpan=Math.min(r1,merge[1].r)-r+1;td.colSpan=Math.min(c1,merge[1].c)-c+1;}
        if(widths.get(c)===0)td.style.display='none';styleCell(td,cell);td.textContent=text(cell);tr.append(td);
      }
      table.append(tr);
    }
    page.dataset.width=width;page.style.width=width+'px';page.append(table);
    caption.textContent=sheet.name+' · '+column(c0)+'–'+column(c1)+' 列 · '+r0+'–'+Math.max(r0,r1)+' 行';
  }
  function safeSvg(value) {
    const doc=new DOMParser().parseFromString(value,'image/svg+xml');
    if(doc.querySelector('parsererror'))throw Error('slide_render_error');
    doc.querySelectorAll('script,iframe,object,embed,audio,video').forEach(n=>n.remove());
    for(const el of doc.querySelectorAll('*'))for(const attribute of [...el.attributes]) {
      const name=attribute.name.toLowerCase(),value=attribute.value.trim();
      if(name.startsWith('on')||(/href$|^src$/.test(name)&&!value.startsWith('#')&&!/^data:image\//.test(value)))el.removeAttribute(attribute.name);
    }
    return document.importNode(doc.documentElement,true);
  }
  function render(index) {
    if(!pages.length)return;
    current=Math.max(0,Math.min(pages.length-1,index));page.replaceChildren();ready=false;
    if(kind==='xlsx')spreadsheet(pages[current]);
    else {
      const svg=safeSvg(window.HcsPptx.renderSlideToSvg(presentation,slides[current]));
      const box=(svg.getAttribute('viewBox')||'0 0 960 540').split(/[ ,]+/).map(Number);
      page.dataset.width=box[2]||960;page.style.width=(box[2]||960)+'px';page.append(svg);
      caption.textContent='第 '+(current+1)+' 张幻灯片';
    }
    ready=true;fit();highlight();publish();document.getElementById('viewport').scrollTo(0,0);
  }
  window.setDark=dark=>{document.body.classList.toggle('dark',!!dark);document.documentElement.classList.toggle('dark',!!dark);};
  window.setPage=index=>render(index-1);
  window.setZoom=value=>{zoom=Math.max(.5,Math.min(5,value));fit();};
  window.highlightTerms=value=>{terms=Array.isArray(value)?value:[];highlight();};
  window.focusText=value=>{if(!ready||!value)return;const hit=page.querySelector('mark');if(hit)hit.scrollIntoView({block:'center',inline:'nearest'});};
  window.loadDocument=async (format,initialPage=1)=>{
    if(kind)return;kind=format;
    try{
      let response;
      try{response=await fetch('document.bin');}catch{}
      // ArkWeb rawfile is a non-fetchable resource scheme. The synthetic
      // HTTPS origin is always intercepted by the host, serving local bytes.
      if(!response?.ok)response=await fetch('https://hcs.local/office/document.bin',{cache:'no-store'});
      if(!response.ok)throw Error('read_failed');
      const buffer=await response.arrayBuffer();if(buffer.byteLength>32*1024*1024)throw Error('resource_limit');
      if(kind==='xlsx') {
        workbook=new ExcelJS.Workbook();await workbook.xlsx.load(buffer);
        for(const sheet of workbook.worksheets){
          if(sheet.state==='hidden'||sheet.state==='veryHidden')continue;
          if(sheet.rowCount>200000)throw Error('resource_limit');
          for(let r=1;r<=Math.max(1,sheet.rowCount);r+=MAX_ROWS)for(let c=1;c<=Math.max(1,sheet.columnCount);c+=MAX_COLS){
            if(pages.length>=5000)throw Error('resource_limit');pages.push({sheet:sheet.id,r,c});
          }
        }
      } else {
        presentation=await window.HcsPptx.loadPresentation(new Uint8Array(buffer));slides=window.HcsPptx.getSlides(presentation);
        if(slides.length>1000)throw Error('resource_limit');pages=slides.map((_,index)=>index);
      }
      if(!pages.length)throw Error('empty_document');status.textContent='';render(initialPage-1);
    } catch(error){status.textContent=error.message==='resource_limit'?'文档较大，暂时无法在此预览；可切换文字模式。':'原版式加载失败，可重试或切换文字模式。';document.title='HCS_ERROR';}
  };
  window.addEventListener('resize',fit);
})();
