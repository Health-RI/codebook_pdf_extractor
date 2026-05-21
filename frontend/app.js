// ─── State ─────────────────────────────────────────────────────────
const S = {
  loaded:false, pages:0, page:0,
  running:false, vars:[], selIdx:-1,
  highlights:[], scale:2,
  prov:'claude', mod:'claude-sonnet-4-20250514', lbl:'claude-sonnet-4',
  key:'', device:'cpu', icons:false,
  currentView:'cards', tables:[], csvws:[], hoverTimer:null,
};

const MODELS = {
  claude:      ['claude-sonnet-4-20250514','claude-haiku-4-5-20251001'],
  mistral:     ['mistral-small-latest','open-mistral-7b','mistral-medium-latest','mistral-large-latest'],
  kimi:        ['kimi-k2.6','kimi-k2.5'],
  huggingface: ['Qwen/Qwen2.5-3B-Instruct','microsoft/Phi-3.5-mini-instruct','mistralai/Mistral-7B-Instruct-v0.3'],
};

// Restore persisted settings
try { Object.assign(S, JSON.parse(localStorage.getItem('cx')||'{}')); } catch(e){}
const save = () => localStorage.setItem('cx', JSON.stringify(
  {prov:S.prov,mod:S.mod,lbl:S.lbl,key:S.key,device:S.device,scale:S.scale,icons:S.icons}
));

// ─── DOM refs ──────────────────────────────────────────────────────
const g  = id => document.getElementById(id);
const lp = g('lp');
const settBtn=g('settBtn'), settDrawer=g('settDrawer');
const uploadArea=g('uploadArea'), fileIn=g('fileIn');
const pdfViewer=g('pdfViewer'), pdfImg=g('pdfImg');
const hoverTooltip=g('hoverTooltip');
const pageNav=g('pageNav'), prevBtn=g('prevBtn'), nextBtn=g('nextBtn'), pgInfo=g('pgInfo');
const hlBadge=g('hlBadge');
const outPH=g('outPH'), progView=g('progView'), resView=g('resView');
const varList=g('varList'), searchInput=g('searchInput'), cntLbl=g('cntLbl');
const runBtn=g('runBtn'), iPlay=g('iPlay'), iStop=g('iStop');
const mdWrap=g('mdWrap'), mdBtn=g('mdBtn'), mdLbl=g('mdLbl'), mdDrop=g('mdDrop');
const errToast=g('errToast'), progMsg=g('progMsg');
const sProvider=g('sProvider'), sKey=g('sKey'), sModel=g('sModel');
const sDev=g('sDev'), sScale=g('sScale'), sScapLbl=g('sScapLbl');
const sIcons=g('sIcons');
const sKeyRow=g('sKeyRow'), sDevRow=g('sDevRow');
const reupBtn=g('reupBtn');

// View elements
const viewCards=g('viewCards'), viewTable=g('viewTable'), viewCsvw=g('viewCsvw'), viewRaw=g('viewRaw');
const tableList=g('tableList'), csvwList=g('csvwList'), rawJson=g('rawJson');

// ─── Settings drawer ───────────────────────────────────────────────
let closeT;
settBtn.addEventListener('mouseenter', () => { clearTimeout(closeT); settDrawer.classList.add('open'); });
settDrawer.addEventListener('mouseenter', () => clearTimeout(closeT));
lp.addEventListener('mousemove', e => {
  if (!settDrawer.contains(e.target) && e.target !== settBtn) {
    clearTimeout(closeT);
    closeT = setTimeout(() => settDrawer.classList.remove('open'), 180);
  }
});
lp.addEventListener('mouseleave', () => {
  closeT = setTimeout(() => settDrawer.classList.remove('open'), 200);
});

// ─── Settings UI sync ──────────────────────────────────────────────
function syncSettings() {
  sProvider.value = S.prov;
  sKey.value      = S.key;
  sDev.value      = S.device;
  sScale.value    = S.scale;
    sScapLbl.textContent = S.scale + '×';
  sIcons.checked = S.icons;
  sKeyRow.style.display = S.prov === 'huggingface' ? 'none' : '';
  sDevRow.style.display = S.prov === 'huggingface' ? '' : 'none';
  sModel.innerHTML = (MODELS[S.prov]||[])
    .map(m=>`<option value="${m}" ${m===S.mod?'selected':''}>${m}</option>`).join('');
  mdLbl.textContent = S.lbl;
  document.querySelectorAll('.ddi').forEach(el =>
    el.classList.toggle('sel', el.dataset.mod === S.mod)
  );
}

sProvider.addEventListener('change', () => {
  S.prov = sProvider.value;
  S.mod  = MODELS[S.prov][0];
  S.lbl  = S.mod.split('/').pop().split('-').slice(0,3).join('-');
  syncSettings(); save();
});
sKey.addEventListener('input',    () => { S.key    = sKey.value;           save(); });
sModel.addEventListener('change', () => { S.mod    = sModel.value;
                                          S.lbl    = sModel.value.split('/').pop();
                                          mdLbl.textContent = S.lbl;        save(); syncSettings(); });
sDev.addEventListener('change',   () => { S.device = sDev.value;           save(); });
sScale.addEventListener('input',  () => {
  S.scale = parseFloat(sScale.value);
  sScapLbl.textContent = S.scale + '×'; save();
  if (S.loaded) loadPage();
});
sIcons.addEventListener('change', () => { S.icons = sIcons.checked; save(); });

// ─── Reupload ──────────────────────────────────────────────────────
reupBtn.addEventListener('click', () => {
  // Reset state
  S.loaded=false; S.pages=0; S.page=0; S.highlights=[]; S.selIdx=-1; S.vars=[]; S.tables=[]; S.csvws=[];
  // Reset UI
  uploadArea.style.display = 'flex';
  pdfViewer.classList.remove('on');
  pageNav.classList.remove('on');
  reupBtn.classList.remove('on');
  showPH();
  fileIn.value = '';
  // Clear results
  varList.innerHTML = '';
  tableList.innerHTML = '';
  csvwList.innerHTML = '';
  rawJson.textContent = '';
  searchInput.value = '';
});

// ─── File upload ───────────────────────────────────────────────────
uploadArea.addEventListener('click', e => { if(!e.target.closest('input')) fileIn.click(); });
fileIn.addEventListener('change', () => { if(fileIn.files[0]) doUpload(fileIn.files[0]); });
uploadArea.addEventListener('dragover',  e => { e.preventDefault(); uploadArea.classList.add('drag'); });
uploadArea.addEventListener('dragleave', ()=> uploadArea.classList.remove('drag'));
uploadArea.addEventListener('drop', e => {
  e.preventDefault(); uploadArea.classList.remove('drag');
  const f = e.dataTransfer.files[0];
  if (f && f.type==='application/pdf') doUpload(f);
});

async function doUpload(file) {
  const fd = new FormData(); fd.append('file', file);
  try {
    const d = await fetch('/upload', {method:'POST', body:fd}).then(r=>r.json());
    S.loaded=true; S.pages=d.pages; S.page=0; S.highlights=[]; S.selIdx=-1;
    uploadArea.style.display = 'none';
    pdfViewer.classList.add('on');
    pageNav.classList.add('on');
    reupBtn.classList.add('on');
    await loadPage(); updateNav();
    showPH();
  } catch(e) { showErr('Upload failed: ' + e.message); }
}

// ─── Page rendering ────────────────────────────────────────────────
async function loadPage(pg=S.page, hl=S.highlights) {
  const curHl = hl.filter(h => (h.page-1)===pg);
  const hlp   = curHl.length ? encodeURIComponent(JSON.stringify(curHl)) : '';
  pdfImg.style.opacity = '.45';
  pdfImg.onload = () => { pdfImg.style.opacity='1'; };
  pdfImg.src = `/page/${pg}?scale=${S.scale}&highlights=${hlp}&t=${Date.now()}`;
}

function updateNav() {
  pgInfo.textContent  = `${S.page+1} / ${S.pages}`;
  prevBtn.disabled    = S.page === 0;
  nextBtn.disabled    = S.page >= S.pages-1;
}

prevBtn.addEventListener('click', () => {
  if (S.page>0) { S.page--; S.highlights=[]; loadPage(); updateNav(); clearHL(); }
});
nextBtn.addEventListener('click', () => {
  if (S.page<S.pages-1) { S.page++; S.highlights=[]; loadPage(); updateNav(); clearHL(); }
});

function clearHL() {
  S.selIdx=-1; hlBadge.classList.remove('on');
  document.querySelectorAll('.vc.sel').forEach(c=>c.classList.remove('sel'));
}

// ─── Hover tooltip for PDF ─────────────────────────────────────────
pdfImg.addEventListener('mousemove', e => {
  if (!S.tables.length) return;

  const rect = pdfImg.getBoundingClientRect();
  const scaleX = rect.width / pdfImg.naturalWidth;
  const scaleY = rect.height / pdfImg.naturalHeight;

  const x = (e.clientX - rect.left) / scaleX;
  const y = (e.clientY - rect.top) / scaleY;

  // Find element under cursor
  const hovered = findElementAt(x, y, S.page + 1);
  if (hovered) {
    hoverTooltip.textContent = hovered.name || hovered.label || 'Unknown';
    hoverTooltip.style.left = (e.clientX + 10) + 'px';
    hoverTooltip.style.top = (e.clientY - 30) + 'px';
    hoverTooltip.classList.add('on');

    // Show temporary highlight
    S.highlights = [{
      page: hovered._page,
      l: hovered._bbox.l, t: hovered._bbox.t,
      r: hovered._bbox.r, b: hovered._bbox.b,
      origin: hovered._origin || 'bottomleft',
    }];
    loadPage();
  } else {
    hoverTooltip.classList.remove('on');
  }
});

pdfImg.addEventListener('mouseleave', () => {
  hoverTooltip.classList.remove('on');
  if (S.selIdx === -1) {
    S.highlights = [];
    loadPage();
  }
});

function findElementAt(x, y, page) {
  // Find row that contains this point
  let allRows = [];
  S.tables.forEach((table, ti) => {
    (table.rows || []).forEach((row, ri) => {
      allRows.push({...row, _tableIdx: ti, _rowIdx: ri});
    });
  });

  return allRows.find(r => {
    if (r._page !== page || !r._bbox) return false;
    const b = r._bbox;
    // Handle coordinate systems
    const pageH = pdfImg.naturalHeight / S.scale; // approximate
    const t = r._origin === 'bottomleft' ? pageH - b.t : b.t;
    const bot = r._origin === 'bottomleft' ? pageH - b.b : b.b;
    return x >= b.l && x <= b.r && y >= Math.min(t, bot) && y <= Math.max(t, bot);
  });
}

// ─── Right panel states ────────────────────────────────────────────
function showPH()  { outPH.style.display='flex'; progView.classList.remove('on'); resView.classList.remove('on'); }
function showProg(){ outPH.style.display='none'; progView.classList.add('on');    resView.classList.remove('on'); }
function showRes() { outPH.style.display='none'; progView.classList.remove('on'); resView.classList.add('on');    }

// ─── View toggle ───────────────────────────────────────────────────
document.querySelectorAll('.vtBtn').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.vtBtn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    S.currentView = btn.dataset.view;

    document.querySelectorAll('.viewPane').forEach(p => p.classList.remove('active'));
    g('view' + S.currentView.charAt(0).toUpperCase() + S.currentView.slice(1)).classList.add('active');

    renderCurrentView();
  });
});

function renderCurrentView() {
  if (!S.tables.length) return;

  switch(S.currentView) {
    case 'cards': renderVars(S.tables, searchInput.value); break;
    case 'table': renderTableView(S.tables, searchInput.value); break;
    case 'csvw': renderCsvwView(S.csvws); break;
    case 'raw': renderRawView(S.tables); break;
  }
}

// ─── Run / Stop ────────────────────────────────────────────────────
runBtn.addEventListener('click', async () => {
  if (S.running) {
    await fetch('/extract/stop', {method:'POST'});
    S.running=false; setBtn(false); showPH(); return;
  }
  if (!S.loaded)                         { showErr('Upload a PDF first'); return; }
  if (S.prov!=='huggingface' && !S.key)  { showErr('Enter an API key in Settings ⚙'); settDrawer.classList.add('open'); return; }

  S.running=true; setBtn(true); showProg(); stepUI(0);
  try {
    await fetch('/extract', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({provider:S.prov, model:S.mod, api_key:S.key, device:S.device, icons:S.icons}),
    });
    poll();
  } catch(e) { showErr(e.message); S.running=false; setBtn(false); showPH(); }
});

let pollT;
function poll() {
  clearInterval(pollT);
  pollT = setInterval(async () => {
    try {
      const d = await fetch('/extract/status').then(r=>r.json());
      stepUI(d.step);
      if (d.msg) progMsg.textContent = d.msg;
      if (d.done) {
        clearInterval(pollT); S.running=false; setBtn(false);
        if (d.error) { showErr(d.error); showPH(); }
        else {
          S.tables = await fetch('/tables').then(r=>r.json());
          S.csvws = await fetch('/csvws').then(r=>r.json());
          renderCurrentView();
          showRes();
        }
      }
    } catch(e) { clearInterval(pollT); S.running=false; setBtn(false); }
  }, 500);
}

function setBtn(on) {
  iPlay.style.display = on ? 'none' : ''; iStop.style.display = on ? '' : 'none';
  runBtn.classList.toggle('stop', on);
}
function stepUI(n) {
  [1,2,3].forEach(i => {
    const r=g('sr'+i);
    r.classList.toggle('active', i===n);
    r.classList.toggle('done',   i<n);
  });
}

// ─── Variable cards view ───────────────────────────────────────────
function renderVars(tables, filt='') {
  const q = filt.toLowerCase();

  let allRows = [];
  tables.forEach((table, ti) => {
    (table.rows || []).forEach((row, ri) => {
      allRows.push({
        ...row,
        _tableIdx: ti,
        _rowIdx: ri,
        _tableName: table.table_name || 'Table',
        _columns: table.columns || []
      });
    });
  });

  const list = q ? allRows.filter(r =>
    (r.name   ||'').toLowerCase().includes(q) ||
    (r.label  ||'').toLowerCase().includes(q) ||
    (r._tableName||'').toLowerCase().includes(q) ||
    ((r.available_in||[]).join(' ')).toLowerCase().includes(q)
  ) : allRows;

  cntLbl.textContent = list.length + ' row' + (list.length!==1?'s':'');

  varList.innerHTML = list.map(r => {
    const oi  = allRows.indexOf(r);
    const avail = r.available_in || [];
    const hasLoc  = r._page && r._bbox;
    const colTags = avail.slice(0,6).map(c=>`<span class="tag tk">${escHtml(c)}</span>`).join('');
    const moreTg  = avail.length>6 ? `<span class="tag tc">+${avail.length-6}</span>` : '';
    const tblTag  = `<span class="tag tc">${escHtml(r._tableName)}</span>`;
    const nTag    = r.n_items  ? `<span class="tag tn">${r.n_items} items</span>` : '';
    const pgPill  = hasLoc ? `<span class="vpg" data-oi="${oi}">p.${r._page}</span>` : '';
    return `<div class="vc" data-oi="${oi}">
  <div class="vr1"><span class="vn">${escHtml(r.name||'—')}</span>${pgPill}</div>
  <div class="vlb">${escHtml(r.label||'')}</div>
  <div class="trow">${tblTag}${nTag}${colTags}${moreTg}</div>
</div>`;
  }).join('');

  varList.querySelectorAll('.vc').forEach(el => {
    el.addEventListener('click', e => {
      const pill = e.target.closest('.vpg');
      selVar(+(pill||el).dataset.oi);
    });
    // Hover support
    el.addEventListener('mouseenter', () => {
      const idx = +el.dataset.oi;
      previewVar(idx);
    });
    el.addEventListener('mouseleave', () => {
      if (S.selIdx === -1) {
        S.highlights = [];
        loadPage();
      }
    });
  });
}

function previewVar(idx) {
  let allRows = [];
  S.tables.forEach((table, ti) => {
    (table.rows || []).forEach((row, ri) => {
      allRows.push({...row, _tableIdx: ti, _rowIdx: ri, _tableName: table.table_name});
    });
  });
  const r = allRows[idx]; if (!r) return;

  if (r._page && r._bbox) {
    S.page = r._page - 1;
    S.highlights = [{
      page:r._page, l:r._bbox.l, t:r._bbox.t, r:r._bbox.r, b:r._bbox.b,
      origin: r._origin || 'bottomleft',
    }];
    loadPage(); updateNav();
  }
}

function selVar(idx) {
  let allRows = [];
  S.tables.forEach((table, ti) => {
    (table.rows || []).forEach((row, ri) => {
      allRows.push({...row, _tableIdx: ti, _rowIdx: ri, _tableName: table.table_name});
    });
  });
  const r = allRows[idx]; if (!r) return;
  S.selIdx = idx;
  document.querySelectorAll('.vc').forEach(el =>
    el.classList.toggle('sel', +el.dataset.oi===idx)
  );
  if (r._page && r._bbox) {
    S.page = r._page - 1;
    S.highlights = [{
      page:r._page, l:r._bbox.l, t:r._bbox.t, r:r._bbox.r, b:r._bbox.b,
      origin: r._origin || 'bottomleft',
    }];
    loadPage(); updateNav();
    hlBadge.textContent = '⬛ ' + (r.name||'');
    hlBadge.classList.add('on');
    const card = varList.querySelector(`.vc[data-oi="${idx}"]`);
    card?.scrollIntoView({block:'nearest', behavior:'smooth'});
  }
}

// ─── Table view ────────────────────────────────────────────────────
function renderTableView(tables, filt='') {
  const q = filt.toLowerCase();

  tableList.innerHTML = tables.map((table, ti) => {
    const cols = table.columns || [];
    const rows = (table.rows || []).filter(r => {
      if (!q) return true;
      return (r.name||'').toLowerCase().includes(q) || 
             (r.label||'').toLowerCase().includes(q);
    });

    if (!rows.length) return '';

    const headerCells = ['Variable', 'Description', ...cols.map(c => c.name || c.label || '')];
    const headerRow = headerCells.map(h => `<th>${escHtml(h)}</th>`).join('');

    const bodyRows = rows.map(r => {
      const avail = new Set(r.available_in || []);
      const cells = [
        `<td class="td-name">${escHtml(r.name || '')}</td>`,
        `<td class="td-desc">${escHtml(r.label || '')}</td>`,
        ...cols.map(c => {
          const isAvail = avail.has(c.name);
          return `<td class="td-bool ${isAvail ? 'yes' : 'no'}">${isAvail ? '✓' : '—'}</td>`;
        })
      ];
      return `<tr>${cells.join('')}</tr>`;
    }).join('');

    return `
      <div class="tableGroup">
        <div class="tableTitle">${escHtml(table.table_name || 'Table ' + (ti+1))}</div>
        <div class="tableWrapper">
          <table class="dataTable">
            <thead><tr>${headerRow}</tr></thead>
            <tbody>${bodyRows}</tbody>
          </table>
        </div>
        <div class="tableMeta">${rows.length} rows × ${cols.length} columns | Type: ${table.table_type || 'generic'}</div>
      </div>
    `;
  }).join('');

  // Update count
  const totalRows = tables.reduce((sum, t) => sum + (t.rows || []).length, 0);
  cntLbl.textContent = totalRows + ' rows across ' + tables.length + ' tables';
}

// ─── CSVW view ─────────────────────────────────────────────────────
function renderCsvwView(csvws) {
  csvwList.innerHTML = csvws.map((csvw, ci) => {
    const meta = csvw.metadata || {};
    const data = csvw.data || [];
    const tableName = csvw.table_name || meta.dc_title || 'Table ' + (ci+1);

    // Show metadata
    const metaHtml = `
      <div class="csvwMeta">
        <div class="csvwTitle">${escHtml(tableName)}</div>
        <div class="csvwContext">@context: ${escHtml(meta['@context'] || 'http://www.w3.org/ns/csvw')}</div>
        <div class="csvwDesc">${escHtml(meta['dc:description'] || '')}</div>
        <div class="csvwSchema">
          <div class="schemaTitle">Schema Columns:</div>
          ${(meta.tables?.[0]?.tableSchema?.columns || []).map(c => `
            <div class="schemaCol">
              <span class="colName">${escHtml(c.name)}</span>
              <span class="colType">${escHtml(c.datatype)}</span>
              <span class="colDesc">${escHtml(c['dc:description'] || '')}</span>
            </div>
          `).join('')}
        </div>
      </div>
    `;

    // Show data preview (first 5 rows)
    const previewData = data.slice(0, 5);
    const allKeys = Object.keys(data[0] || {});
    const dataHtml = previewData.length ? `
      <div class="csvwData">
        <div class="dataTitle">Data Preview (${data.length} rows total)</div>
        <div class="tableWrapper">
          <table class="dataTable compact">
            <thead><tr>${allKeys.map(k => `<th>${escHtml(k)}</th>`).join('')}</tr></thead>
            <tbody>
              ${previewData.map(row => `
                <tr>${allKeys.map(k => `<td>${escHtml(String(row[k] ?? ''))}</td>`).join('')}</tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      </div>
    ` : '<div class="csvwData"><div class="dataTitle">No data</div></div>';

    return `<div class="csvwGroup">${metaHtml}${dataHtml}</div>`;
  }).join('');

  cntLbl.textContent = csvws.length + ' CSVW group' + (csvws.length !== 1 ? 's' : '');
}

// ─── Raw JSON view ─────────────────────────────────────────────────
function renderRawView(tables) {
  rawJson.textContent = JSON.stringify(tables, null, 2);
  cntLbl.textContent = tables.length + ' table' + (tables.length !== 1 ? 's' : '');
}

// ─── Search ─────────────────────────────────────────────────────────
searchInput.addEventListener('input', () => renderCurrentView());

// ─── Model dropdown ────────────────────────────────────────────────
mdBtn.addEventListener('click', e => { e.stopPropagation(); mdDrop.classList.toggle('open'); });
document.addEventListener('click', e => {
  if (!mdWrap.contains(e.target)) mdDrop.classList.remove('open');
});
document.querySelectorAll('.ddi').forEach(el => {
  el.addEventListener('click', e => {
    e.stopPropagation();
    S.prov=el.dataset.prov; S.mod=el.dataset.mod; S.lbl=el.dataset.lbl;
    mdDrop.classList.remove('open');
    syncSettings(); save();
  });
});

// ─── Helpers ───────────────────────────────────────────────────────
function showErr(msg) {
  errToast.textContent=msg; errToast.classList.add('on');
  setTimeout(()=>errToast.classList.remove('on'), 5500);
}
function escHtml(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

// ─── Init ──────────────────────────────────────────────────────────
syncSettings();