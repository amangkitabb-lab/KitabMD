'use strict';

const $ = (id) => document.getElementById(id);
const state = { file:null, info:null, genre:'auto', mode:'auto', data:null,
  selected:0, tab:'edit', previewUrls:new Map(), busy:false, config:null };
let toastTimer;

function notify(message, isError=false) {
  const t = $('toast'); t.textContent = message;
  t.className = `toast show${isError?' error':''}`;
  clearTimeout(toastTimer); toastTimer=setTimeout(()=>t.className='toast', 5500);
}
function readableBytes(b) { return (b / (1024*1024)).toFixed(1).replace('.0','')+' MB'; }
function getMaxPages() { const cfg=state.info||state.config||{}; return state.mode==='ai' ? (cfg.max_pages_ai||40) : state.mode==='native' ? (cfg.max_pages_native||120) : (cfg.max_pages_local||120); }
function escapeHtml(str) { return String(str).replace(/[&<>"']/g,s=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[s])); }
function safeFilename(name) {return (name || 'kitab').replace(/\.pdf$/i, '').replace(/[^a-zA-Z0-9\u0600-\u06FF_ -]/g,'_').slice(0,90) || 'kitab';}
function setBusy(busy, text='Konversi ke Markdown') {
  state.busy=busy;
  $('convertBtn').disabled = busy || !state.file;
  $('convertText').textContent = text;
  $('convertIcon').innerHTML=busy? '<span class="spinner" style="display:block;width:17px;height:17px;border:2px solid #a6c6b7;border-top-color:#fff;border-radius:50%;animation:spin .8s linear infinite"></span>' :
    '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M5 12h14m-6-6 6 6-6 6"/></svg>';
}
const style = document.createElement('style'); style.textContent='@keyframes spin{to{transform:rotate(360deg)}}'; document.head.append(style);

function updateLimit() {
  const max=getMaxPages(); $('limitHint').textContent = `Maks. ${max} / proses`;
  const first=+$('startPage').value || 1;
  const last=+$('endPage').value || Math.min(max,state.info?.pages || max);
  if (last-first+1>max) $('endPage').value= Math.min((state.info?.pages || Infinity), first+max-1);
}
function selectGenre(genre) {
  state.genre=genre;
  document.querySelectorAll('[data-genre]').forEach(el=>el.classList.toggle('selected',el.dataset.genre===genre));
  const hints={auto:'Cocok untuk PDF dengan struktur halaman yang belum diketahui.',
    turath:'Memprioritaskan OCR beresolusi tinggi. Periksa matan, syarah, dan hasyiyah.',
    modern:'Untuk karya Arab kontemporer dan halaman yang lebih sederhana.'};
  $('genreHint').textContent=hints[genre];
}
function selectMode(mode) {
  state.mode=mode;
  document.querySelectorAll('[data-mode]').forEach(el=>el.classList.toggle('selected',el.dataset.mode===mode));
  $('apiField').hidden = mode!=='ai';
  updateLimit();
}
async function fetchJson(url, options) {
  let response;
  try { response = await fetch(url, options); }
  catch(e) {throw Error('Server tidak terhubung. Pastikan aplikasi masih berjalan.');}
  let body; try { body=await response.json(); } catch(e) { throw Error('API Python tidak tersedia. Buka website dari Render Web Service, bukan GitHub Pages atau HTML lokal.'); }
  if(!response.ok) throw Error(typeof body.detail==='string' ? body.detail : `Gagal memproses (HTTP ${response.status}).`);
  return body;
}
async function setFile(file) {
  if(!file) return;
  if(!file.name.toLowerCase().endsWith('.pdf')) {notify('Pilih berkas dengan ekstensi .pdf.',true);return;}
  const maxMB = state.config?.max_upload_mb || 40;
  if(file.size > maxMB*1024*1024) { notify(`Ukuran file melebihi ${maxMB} MB. Pecah PDF terlebih dahulu.`,true); return; }
  for(const url of state.previewUrls.values())URL.revokeObjectURL(url);
  state.previewUrls.clear();
  state.file=file; state.info=null; state.data=null;
  $('emptyState').hidden=false; $('results').hidden=true;
  $('workspaceBadge').classList.remove('ready'); $('workspaceBadge').innerHTML='<span class="badge-dot"></span> Belum ada hasil';
  $('dropZone').classList.add('has-file');
  $('uploadTitle').textContent=file.name; $('uploadSub').textContent='Klik untuk mengganti file';
  $('uploadDetail').textContent=`${readableBytes(file.size)} · PDF`; $('fileSummary').hidden=false;
  $('inspectInfo').textContent='Memeriksa halaman PDF...';
  setBusy(true,'Memeriksa dokumen...');
  try {
    const form=new FormData(); form.append('file',file,file.name);
    const info=await fetchJson('/api/inspect',{method:'POST',body:form});
    state.info=info;
    $('startPage').value='1'; $('endPage').value=Math.min(info.pages,getMaxPages());
    $('startPage').max=info.pages; $('endPage').max=info.pages;
    const digital=info.sample_text_pages>0;
    $('inspectInfo').textContent = `${info.pages} halaman · ${digital?'Teks digital terdeteksi':'Kemungkinan PDF scan'} · sampel Arab ${Math.round(info.sample_arabic_ratio*100)}%`;
    if(info.pages>getMaxPages()) notify(`Kitab memiliki ${info.pages} halaman. Konversi bertahap per ${getMaxPages()} halaman untuk menjaga kestabilan.`);
  } catch(e) {
    $('inspectInfo').textContent='Pemeriksaan PDF gagal';
    state.file=null; notify(e.message,true);
  } finally { setBusy(false); }
}

function currentPage(){return state.data?.pages[state.selected];}
function showResult(data){
  state.data=data; state.selected=0;
  $('emptyState').hidden=true; $('results').hidden=false;
  $('workspaceBadge').classList.add('ready'); $('workspaceBadge').innerHTML='<span class="badge-dot"></span> Hasil tersedia';
  $('statPages').textContent=data.converted;
  $('statArabic').textContent=Math.round(data.arabic_ratio*100)+'%';
  $('statBlank').textContent=data.empty_pages;
  $('pageSpan').textContent = `${data.start}–${data.end}`;
  const container=$('pagePills');container.replaceChildren();
  data.pages.forEach((p,index)=>{
    const btn=document.createElement('button');btn.type='button';
    btn.className='page-pill'; btn.textContent=p.number;btn.title=`Halaman PDF ${p.number}`;
    btn.addEventListener('click',()=>openPage(index));
    container.append(btn);
  });
  openPage(0);
  $('results').scrollIntoView({behavior:'smooth',block:'nearest'});
}
let previewSequence=0;
async function renderPdfPage(pageNumber) {
  const seq=++previewSequence;
  const img=$('pdfPageImage'),loading=$('previewLoading');
  img.hidden=true;loading.hidden=false;loading.textContent='Menyiapkan halaman PDF...';
  if(state.previewUrls.has(pageNumber)){
    img.src=state.previewUrls.get(pageNumber);img.hidden=false;loading.hidden=true;return;
  }
  if(!state.file){loading.textContent='Pilih PDF untuk melihat halaman asli.';return;}
  const form=new FormData();form.append('file',state.file,state.file.name);form.append('page',pageNumber);
  try{
    const response=await fetch('/api/render-page',{method:'POST',body:form});
    if(!response.ok)throw Error('Halaman gagal dirender.');
    const blob=await response.blob();
    const url=URL.createObjectURL(blob);
    state.previewUrls.set(pageNumber,url);
    if(seq!==previewSequence)return;
    img.src=url;img.hidden=false;loading.hidden=true;
  }catch(e){if(seq===previewSequence){loading.textContent='Pratinjau tidak tersedia. Periksa PDF sumber.';}}
}
function openPage(index){
  const item=state.data?.pages[index]; if(!item)return;
  state.selected=index;
  document.querySelectorAll('.page-pill').forEach((button,i)=>button.classList.toggle('active',i===index));
  $('pdfPageLabel').textContent=`Halaman ${item.number}`;
  renderPdfPage(item.number);
  $('markdownEditor').value=item.markdown;
  $('engineLabel').textContent=`Mesin: ${item.engine}`;
  $('charCount').textContent=`${item.markdown.length.toLocaleString('id-ID')} karakter`;
  renderMarkdown(item.markdown);
  const list=$('qualityList');list.replaceChildren();
  const warnings=item.warnings.length ? item.warnings : ['Tinjau hasil terhadap PDF sebelum dikutip sebagai teks kitab.'];
  for(const warning of warnings){const li=document.createElement('li');li.textContent=warning;list.append(li);}
}
function setTab(which){
  state.tab=which;
  $('tabEdit').classList.toggle('selected',which==='edit');
  $('tabPreview').classList.toggle('selected',which==='preview');
  $('markdownEditor').hidden=which!=='edit'; $('markdownRender').hidden=which!=='preview';
  if(which==='preview')renderMarkdown(currentPage()?.markdown || '');
}
function inlineMarkup(line){
  // Escape first, then add a deliberately limited set of Markdown spans.
  return escapeHtml(line).replace(/\*\*(.+?)\*\*/g,'<strong>$1</strong>')
    .replace(/(?<!\*)\*(?!\*)([^*]+)\*(?!\*)/g,'<em>$1</em>');
}
function renderMarkdown(markdown) {
  const root=$('markdownRender');root.replaceChildren();
  const lines=markdown.split(/\r?\n/);
  let paragraph=[]; let table=null;
  const flush=()=>{
    if(paragraph.length){
      const p=document.createElement('p');p.setAttribute('dir','auto');
      p.innerHTML=inlineMarkup(paragraph.join(' '));root.append(p);paragraph=[];
    }
  };
  for(let i=0;i<lines.length;i++) {
    let text=lines[i].trim();
    if(!text){ flush();table=null;continue; }
    if(/^<!--.*-->$/.test(text)){flush();continue;}
    const heading=text.match(/^(#{1,6})\s+(.*)$/);
    if(heading){flush(); const h=document.createElement('h'+Math.min(heading[1].length,6));h.setAttribute('dir','auto');h.innerHTML=inlineMarkup(heading[2]);root.append(h);continue;}
    if(/^>\s?/.test(text)){flush();const b=document.createElement('blockquote');b.setAttribute('dir','auto');b.innerHTML=inlineMarkup(text.replace(/^>\s?/,''));root.append(b);continue;}
    if(/^[-*]\s+/.test(text)){flush();const ul= root.lastElementChild?.tagName==='UL' ? root.lastElementChild : document.createElement('ul');const li=document.createElement('li');li.setAttribute('dir','auto');li.innerHTML=inlineMarkup(text.slice(2));ul.append(li);if(!ul.isConnected)root.append(ul);continue;}
    if(/^\|.*\|$/.test(text)){
      flush(); const cells=text.split('|').slice(1,-1).map(s=>s.trim());
      if(cells.every(c=>/^:?-{3,}:?$/.test(c)))continue;
      if(!table){table=document.createElement('table');root.append(table);}
      const tr=document.createElement('tr');for(const cell of cells){const td=document.createElement(table.rows.length?'td':'th');td.setAttribute('dir','auto');td.innerHTML=inlineMarkup(cell);tr.append(td);} table.append(tr);continue;
    }
    table=null;paragraph.push(text);
  }
  flush();
}
function buildMd(){
  if(!state.data)return '';
  const parts=[];
  // These are provenance comments, not invented text or chapter titles.
  const source=(state.file?.name || 'document.pdf').replace(/-->/g, '');
  parts.push(`<!-- Sumber PDF: ${source} -->`);
  for(const page of state.data.pages){
    if($('pageMarkers').checked)parts.push(`<!-- Halaman PDF: ${page.number} -->`);
    parts.push((page.markdown||'').trim());
  }
  return parts.filter(Boolean).join('\n\n')+'\n';
}
function saveBlob(blob,filename){
  const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=filename;
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),2500);
}
async function runConversion(){
  if(state.busy || !state.file || !state.info)return;
  const first=Number($('startPage').value), last=Number($('endPage').value), count=last-first+1;
  if(!Number.isInteger(first)||!Number.isInteger(last)||first<1||last>state.info.pages||count<1){notify(`Pilih halaman 1 sampai ${state.info.pages}.`,true);return;}
  if(count>getMaxPages()){notify(`Maksimal ${getMaxPages()} halaman per proses.`,true);return;}
  if(state.mode==='ai' && !$('apiKey').value.trim()){notify('Masukkan API key Mistral untuk OCR AI.',true);return;}
  setBusy(true,state.mode==='ai'?'OCR AI sedang bekerja...':state.mode==='native'?'Mengekstrak teks...':'Memproses halaman...');
  try{
    const form=new FormData();form.append('file',state.file,state.file.name);
    form.append('start',first);form.append('end',last);form.append('genre',state.genre);form.append('mode',state.mode);
    form.append('keep_notes',$('splitFootnotes').checked?'true':'false');
    form.append('remove_tatweel',$('removeTatweel').checked?'true':'false');
    if(state.mode==='ai')form.append('api_key',$('apiKey').value);
    const data=await fetchJson('/api/convert',{method:'POST',body:form});
    if(state.mode==='ai')$('apiKey').value='';
    showResult(data);
    notify(`Selesai: ${data.converted} halaman berhasil diproses. Periksa hasil sebelum dipakai.`);
  }catch(e){notify(e.message,true)}finally{setBusy(false)}
}
async function downloadZip(){
  if(!state.data)return;
  try{
    const response=await fetch('/api/export/zip',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({filename:state.file.name,pages:state.data.pages.map(p=>({number:p.number,markdown:p.markdown})),
        metadata:{mode:state.mode,genre:state.genre,source_pages:[state.data.start,state.data.end]}})
    });
    if(!response.ok)throw Error('Gagal membuat ZIP halaman.');
    saveBlob(await response.blob(),safeFilename(state.file.name)+'_per_halaman.zip');
  }catch(e){notify(e.message,true)}
}

$('dropZone').addEventListener('click',()=>$('fileInput').click());
$('dropZone').addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();$('fileInput').click();}});
$('fileInput').addEventListener('change',e=>setFile(e.target.files?.[0]));
for(const name of ['dragenter','dragover'])$('dropZone').addEventListener(name,e=>{e.preventDefault();$('dropZone').classList.add('dragging');});
for(const name of ['dragleave','drop'])$('dropZone').addEventListener(name,e=>{e.preventDefault();$('dropZone').classList.remove('dragging');});
$('dropZone').addEventListener('drop',e=>setFile(e.dataTransfer.files?.[0]));
document.querySelectorAll('[data-genre]').forEach(btn=>btn.addEventListener('click',()=>selectGenre(btn.dataset.genre)));
document.querySelectorAll('[data-mode]').forEach(btn=>btn.addEventListener('click',()=>selectMode(btn.dataset.mode)));
$('convertBtn').addEventListener('click',runConversion);
$('startPage').addEventListener('change',updateLimit);
$('markdownEditor').addEventListener('input',()=>{const p=currentPage();if(!p)return;p.markdown=$('markdownEditor').value;
  $('charCount').textContent=`${p.markdown.length.toLocaleString('id-ID')} karakter`;
});
$('tabEdit').addEventListener('click',()=>setTab('edit'));
$('tabPreview').addEventListener('click',()=>setTab('preview'));
$('downloadMd').addEventListener('click',()=>{if(state.data){saveBlob(new Blob([buildMd()],{type:'text/markdown;charset=utf-8'}),safeFilename(state.file.name)+'.md');}});
$('downloadZip').addEventListener('click',downloadZip);
$('copyBtn').addEventListener('click',async()=>{
  if(!state.data)return;
  try{await navigator.clipboard.writeText(buildMd());notify('Seluruh Markdown sudah disalin.');}
  catch{notify('Clipboard diblokir browser. Gunakan unduhan .md.',true);}
});

// Respect server-side limits for hosted deployments.
(async function loadConfig(){
  try{
    state.config = await fetchJson('/api/config');
    $('serverStatus').hidden=true;
    $('uploadDetail').textContent = `PDF hingga ${state.config.max_upload_mb} MB · file tidak disimpan permanen`;
    updateLimit();
  }catch(e){
    $('serverStatus').hidden=false;
    notify('Server Python tidak terhubung. Periksa deployment Render, bukan GitHub Pages.',true);
  }
})();

// === v2: smart queue. One upload, automatic 2–4 stages and 10-PDF waves. ===
const batchState = { files: [], jobs: [], busy: false, refreshing: false, localFolderEnabled: false };
const BATCH_STORAGE_KEY = 'kitabmd-batches-v2'; // keep existing queue tokens after upgrade
const batchFinal = new Set(['completed','partial','failed','cancelled']);
const batchLabel = {queued:'Dalam antrean',processing:'Sedang diproses',cancel_requested:'Menghentikan...',
  completed:'Selesai',partial:'Selesai sebagian',failed:'Gagal',cancelled:'Dibatalkan',lost:'Tidak tersedia'};
const engineLabel = {auto:'Otomatis',local:'OCR Arab lokal',native:'Teks PDF',ai:'OCR AI (Mistral)'};

function loadSavedBatches(){
  try {
    const value=JSON.parse(localStorage.getItem(BATCH_STORAGE_KEY)||'[]');
    batchState.jobs=Array.isArray(value)?value.filter(x=>/^[a-f0-9]{32}$/.test(x.id)&&typeof x.token==='string').slice(0,12):[];
  }catch{batchState.jobs=[]}
}
function persistBatches(){
  try {localStorage.setItem(BATCH_STORAGE_KEY,JSON.stringify(batchState.jobs.slice(0,12).map(({id,token,lastStatus,notified})=>({id,token,lastStatus,notified}))));}
  catch{/* Users can still download while this tab remains open. */}
}
function chooseBatchFiles(files, fromFolder=false) {
  const pdfs=[...(files||[])].filter(f=>f.name && f.name.toLowerCase().endsWith('.pdf'));
  const max=state.config?.max_batch_files||30;
  batchState.files=pdfs.slice(0,max);
  if(pdfs.length>max)notify(`Folder memuat ${pdfs.length} PDF. ${max} pertama dipilih; sisa dapat diproses dengan impor folder lokal otomatis.`,true);
  else if(fromFolder)notify(`${pdfs.length} PDF ditemukan dalam folder yang dipilih.`);
  updateBatchFiles();
}
function updateBatchFiles(){
  const maxFiles=state.config?.max_batch_files||30;
  const maxTotalMB=state.config?.max_batch_mb||300;
  if(batchState.files.length>maxFiles){notify(`Maksimal ${maxFiles} PDF per antrean.`,true);batchState.files=batchState.files.slice(0,maxFiles);}
  const total=batchState.files.reduce((n,f)=>n+f.size,0);
  const overLimit=total>maxTotalMB*1048576;
  if(overLimit)notify(`Total PDF maksimal ${maxTotalMB} MB. Hapus sebagian dari daftar.`,true);
  $('batchStartBtn').disabled=batchState.busy||!batchState.files.length||overLimit;
  if(!batchState.files.length){$('batchFileSummary').textContent='Belum ada PDF yang dipilih.';return;}
  const header=`<strong>${batchState.files.length} PDF · ${readableBytes(total)} · ${Math.ceil(batchState.files.length/10)} gelombang</strong>`;
  $('batchFileSummary').innerHTML=header+'<div class="batch-draft-list">'+batchState.files.map((f,i)=>
    `<div class="batch-draft-row"><span title="${escapeHtml(f.name)}">${escapeHtml(f.name)}</span><button type="button" data-remove-draft="${i}" aria-label="Hapus ${escapeHtml(f.name)} dari pilihan" title="Hapus dari pilihan sebelum upload">×</button></div>`).join('')+'</div>';
}

function setBatchBusy(value){
  batchState.busy=value;
  $('batchFiles').disabled=value;
  $('batchPickFolder').disabled=value;
  $('batchImportLocalFolder').disabled=value;
  $('batchModeSelect').disabled=value;
  $('batchStartBtn').disabled=value||!batchState.files.length||batchState.files.reduce((sum,f)=>sum+f.size,0)>(state.config?.max_batch_mb||300)*1048576;
  $('batchStartBtn').firstChild.textContent=value?'Mengunggah dan membuat antrean... ':'Kirim & jalankan semua gelombang ';
}
async function submitBatch(){
  if(batchState.busy||!batchState.files.length)return;
  const options=state.config?.notifications||{};
  const batchMode=$('batchModeSelect').value;
  if(batchMode==='ai' && !state.config?.ai_batch_enabled){
    notify('Untuk batch OCR AI, pemilik server harus mengatur MISTRAL_API_KEY di Render.',true);return;
  }
  setBatchBusy(true);
  try{
    const form=new FormData();
    batchState.files.forEach(file=>form.append('files',file,file.name));
    form.append('mode',batchMode); form.append('genre',state.genre); form.append('stages',$('batchStages').value);
    form.append('keep_notes',$('splitFootnotes').checked?'true':'false');
    form.append('remove_tatweel',$('removeTatweel').checked?'true':'false');
    // Email owner is configured server-side; never send arbitrary recipient from browser.
    if(options.telegram)form.append('notify_telegram',$('batchTelegram').value.trim());
    const batch=await fetchJson('/api/batches',{method:'POST',body:form});
    batchState.jobs.unshift({id:batch.id,token:batch.token,lastStatus:'queued',notified:false});
    batchState.jobs=batchState.jobs.slice(0,12);
    batchState.files=[]; $('batchFiles').value=''; $('batchFolderFiles').value=''; updateBatchFiles();persistBatches();
    notify(`${batch.files} PDF masuk antrean. ${batch.waves} gelombang berjalan otomatis tanpa klik lagi.`);
    await refreshBatches();
  }catch(e){notify(e.message,true)}finally{setBatchBusy(false)}
}
function renderBatchJobs(){
  const root=$('batchJobs');
  if(!batchState.jobs.length){root.innerHTML='<div class="batch-queue-empty">Antrean belum ada. Unggah kitab, lalu proses akan berjalan otomatis di server.</div>';return;}
  root.innerHTML=batchState.jobs.map((item,index)=>{
    const s=item.data||{};
    const status=s.status||item.lastStatus||'queued';
    const done=s.processed_pages||0,total=s.total_pages||0;
    const percent=total?Math.round(done/total*100):0;
    const docs=s.documents||[];
    const isFinal=batchFinal.has(status);
    const isError=['partial','failed','cancelled','lost'].includes(status);
    const activeDoc=docs.find(d=>d.id===s.current_document);
    const stageText=activeDoc?`Gelombang ${s.current_wave}/${s.total_waves} · ${escapeHtml(activeDoc.filename)} · tahap ${s.current_stage}/${activeDoc.total_stages}`:
      (isFinal?'Proses telah berakhir':'Menunggu pekerja otomatis...');
    const fileRows=docs.map(d=>{
      const ready=batchFinal.has(d.status);
      const retryAllowed=isFinal && status!=='cancelled' && (d.status==='failed'||d.status==='partial');
      const reprocessAllowed=isFinal && status!=='cancelled' && d.status==='completed';
      const modeOptions=[['original','Mesin sebelumnya'],['auto','Smart Turbo'],['fast','Kilat'],
         ['precision','Hasyiyah teliti'],['local','OCR Arab'],['native','Teks digital']];
      if(state.config?.ai_batch_enabled)modeOptions.push(['ai','OCR AI']);
      const modes=(retryAllowed||reprocessAllowed)?`<select class="batch-doc-mode" data-mode-for="${d.id}" aria-label="Pilihan OCR untuk ${escapeHtml(d.filename)}">${modeOptions.map(([value,label])=>`<option value="${value}">${label}</option>`).join('')}</select>`:'';
      return `<div class="batch-file-row"><div class="batch-file-info"><span class="fname" title="${escapeHtml(d.filename)}">${escapeHtml(d.filename)}</span>
        <span class="fstat">${d.processed_pages}/${d.total_pages} halaman · ${escapeHtml(batchLabel[d.status]||d.status)}</span></div>
        <div class="batch-file-tools">${modes}
        ${ready?`<button type="button" data-action="file" data-index="${index}" data-file="${d.id}" title="Unduh Markdown kitab">↓ .md</button>`:''}
        ${retryAllowed?`<button type="button" data-action="retry-file" data-index="${index}" data-file="${d.id}" title="Ulangi kitab ini saja tanpa upload ulang">↻ Ulangi</button>`:''}
        ${reprocessAllowed?`<button type="button" data-action="reprocess-file" data-index="${index}" data-file="${d.id}" title="Proses semua halaman kitab ini lagi">↻ Proses ulang</button>`:''}
        <button type="button" class="danger" data-action="delete-file" data-index="${index}" data-file="${d.id}" title="Hapus kitab ini saja dari antrean">✕ Hapus</button></div></div>`;
    }).join('');
    return `<article class="batch-job" data-batch="${index}">
      <div class="batch-job-head"><strong>Antrean #${escapeHtml(item.id.slice(0,8))}</strong>
      <span class="status ${isError?'error':''}">${escapeHtml(batchLabel[status]||status)}</span></div>
      <div class="batch-job-sub">${s.files||'…'} PDF · ${s.total_waves||'…'} gelombang · ${escapeHtml(s.stages||'auto')} tahap · ${stageText}</div>
      <div class="batch-progress-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span style="width:${percent}%"></span></div>
      <div class="batch-progress-label"><span>${done} / ${total||'…'} halaman diproses</span><span>${percent}% · ${s.successful_pages||0} sukses · ${s.failed_pages||0} gagal</span></div>
      ${fileRows?`<div class="batch-file-list">${fileRows}</div>`:''}
      ${s.error?`<div class="batch-error">${escapeHtml(s.error)}</div>`:''}
      ${s.notification_error?`<div class="batch-error">Notifikasi jarak jauh: ${escapeHtml(s.notification_error)}</div>`:''}
      <div class="batch-job-btns">
        ${isFinal&&status!=='lost'?`<button class="primary" data-action="download" data-index="${index}">Unduh semua (ZIP)</button>`:''}
        ${!isFinal&&status!=='lost'?`<button data-action="cancel" data-index="${index}">Hentikan</button>`:''}
        ${isFinal&&status!=='cancelled'&&(s.failed_pages||0)>0?`<button data-action="retry" data-index="${index}">Ulangi halaman gagal</button>`:''}
        ${isFinal&&s.files>0&&state.config?.notifications?.email&&(s.notification_status==='pending'||s.notification_status==='failed'||(s.notification_error||'').includes('email:'))?`<button data-action="retry-email" data-index="${index}">✉ Kirim ulang email</button>`:''}
        ${isFinal?`<button data-action="remove" data-index="${index}">Hapus seluruh antrean</button>`:''}
      </div>
    </article>`;
  }).join('');
}
function browserNotice(item,status){
  if(item.notified||!batchFinal.has(status))return;
  item.notified=true;
  const msg = status==='completed'?'Semua PDF dalam antrean selesai. ZIP siap diunduh.':
              status==='partial'?'Antrean selesai sebagian. Periksa laporan di ZIP.':
              status==='failed'?'Antrean selesai dengan kegagalan. Periksa hasil.':'Antrean dibatalkan.';
  notify(msg, status!=='completed');
  if('Notification' in window && Notification.permission==='granted'){
    try{new Notification('KitabMD · '+(batchLabel[status]||status),{body:msg,tag:'kitabmd-'+item.id});}catch{/* Fall back to in-app notification. */}
  }
}
async function refreshBatches(){
  if(batchState.refreshing||!batchState.jobs.length)return;
  batchState.refreshing=true;
  try{
    for(const item of batchState.jobs){
      try{
        const data=await fetchJson('/api/batches/'+item.id,{headers:{'X-Batch-Token':item.token},cache:'no-store'});
        item.data=data;
        item.lastStatus=data.status;
        browserNotice(item,data.status);
      }catch(e){
        item.error=e.message;
        if(/tidak ditemukan|akses ditolak/i.test(e.message)){item.lastStatus='lost';item.data={status:'lost',error:'Data tidak tersedia (kemungkinan server restart tanpa disk persisten, atau masa retensi habis).'};}
      }
    }
    persistBatches();renderBatchJobs();
  }finally{batchState.refreshing=false;}
}
async function batchAction(action,index,file){
  const item=batchState.jobs[index];if(!item)return;
  const headers={'X-Batch-Token':item.token};
  try{
    if(action==='download'||action==='file'){
      const endpoint='/api/batches/'+item.id+(action==='file'?'/files/'+file+'/download':'/download');
      const response=await fetch(endpoint,{headers});
      if(!response.ok){let error;try{error=(await response.json()).detail;}catch{}throw Error(error||'Unduhan gagal.');}
      let filename=action==='file'?(item.data?.documents||[]).find(d=>d.id===file)?.filename.replace(/\.pdf$/i,'.md'):
        `kitabmd_${item.id.slice(0,8)}.zip`;
      saveBlob(await response.blob(),filename||`kitab_${file}.md`);
    }else if(action==='delete-file'){
      const doc=(item.data?.documents||[]).find(d=>d.id===file);
      if(!doc)return;
      if(!window.confirm(`Hapus kitab "${doc.filename}" dari antrean? Hasil dan PDF salinannya di KitabMD akan dihapus; kitab lain tetap aman.`))return;
      await fetchJson('/api/batches/'+item.id+'/files/'+file,{method:'DELETE',headers});
      notify(`Kitab "${doc.filename}" dihapus. Kitab lainnya tetap dalam antrean.`);
      await refreshBatches();
    }else if(action==='retry-file'||action==='reprocess-file'){
      const doc=(item.data?.documents||[]).find(d=>d.id===file);
      if(!doc)return;
      if(action==='reprocess-file'&&!window.confirm(`Proses ulang seluruh ${doc.total_pages} halaman kitab ini? Hasil lamanya akan diganti; kitab lain tidak berubah.`))return;
      const mode=document.querySelector(`[data-mode-for="${file}"]`)?.value||'original';
      const form=new FormData();form.append('mode',mode);
      form.append('all_pages',action==='reprocess-file'?'true':'false');
      await fetchJson('/api/batches/'+item.id+'/files/'+file+'/retry',{method:'POST',headers,body:form});
      item.notified=false;item.lastStatus='queued';persistBatches();await refreshBatches();
      notify(`Kitab "${doc.filename}" dijadwalkan ulang tanpa mengunggah ulang PDF.`);
    }else if(action==='retry-email'){
      await fetchJson('/api/batches/'+item.id+'/notifications/retry',{method:'POST',headers});
      notify('Email laporan dikirim ulang ke alamat pemilik.');await refreshBatches();
    }else if(action==='retry'){
      await fetchJson('/api/batches/'+item.id+'/retry',{method:'POST',headers});
      item.notified=false;item.lastStatus='queued';persistBatches();await refreshBatches();
      notify('Hanya halaman gagal yang masuk kembali ke antrean.');
    }else if(action==='cancel'){
      await fetchJson('/api/batches/'+item.id+'/cancel',{method:'POST',headers});await refreshBatches();
    }else if(action==='remove'){
      if(item.lastStatus!=='lost'){
        const response=await fetch('/api/batches/'+item.id,{method:'DELETE',headers});
        if(!response.ok){let detail;try{detail=(await response.json()).detail;}catch{}throw Error(detail||'Hapus gagal.');}
      }
      batchState.jobs.splice(index,1);persistBatches();renderBatchJobs();
    }
  }catch(e){notify(e.message,true)}
}
function configureBatchOptions(cfg){
  $('batchTelegramRow').hidden=!cfg.notifications?.telegram;
  $('emailNotifyStatus').textContent=cfg.notifications?.email?`Siap · ${cfg.notifications.email_provider||'SMTP'}`:'Belum diatur di .env';
  $('desktopNotifyStatus').textContent=cfg.notifications?.desktop?'Aktif di laptop ini':'Browser saja / server Linux';
  $('turboWorkerCount').innerHTML=`${cfg.ocr_workers||2}<small>pekerja OCR</small>`;
  const enabled=[];
  if(cfg.notifications?.email)enabled.push('email pribadi');
  if(cfg.notifications?.desktop)enabled.push('Windows toast');
  if(cfg.notifications?.telegram)enabled.push('Telegram');
  $('batchNotifyHint').textContent=enabled.length?`Notifikasi selesai: ${enabled.join(', ')}. Pekerjaan dan email tetap diproses server meski tab ditutup; Windows toast memerlukan aplikasi lokal tetap berjalan.`:
    'Email belum dikonfigurasi. Atur NOTIFY_TO_EMAIL + SMTP_APP_PASSWORD di .env. Notifikasi browser hanya ketika halaman terbuka.';
  const max = cfg.max_file_pages||500;
  $('batchFileSummary').title=`Per PDF maksimal ${max} halaman; total file ${cfg.max_batch_mb||80} MB.`;
  updateBatchFiles();
}
$('batchFiles').addEventListener('change',event=>chooseBatchFiles(event.target.files));
$('batchPickFolder').addEventListener('click',()=>$('batchFolderFiles').click());
$('batchFolderFiles').addEventListener('change',event=>chooseBatchFiles(event.target.files,true));
$('batchFileSummary').addEventListener('click',event=>{
  const el=event.target.closest('[data-remove-draft]');if(!el)return;
  const ix=Number(el.dataset.removeDraft);batchState.files.splice(ix,1);updateBatchFiles();
});
$('batchStartBtn').addEventListener('click',submitBatch);
$('batchJobs').addEventListener('click',event=>{
  const button=event.target.closest('[data-action]');if(button)batchAction(button.dataset.action,Number(button.dataset.index),button.dataset.file);
});
$('batchTestNotify').addEventListener('click',async()=>{
  $('batchTestNotify').disabled=true;
  try{
    const result=await fetchJson('/api/notifications/test',{method:'POST'});
    const details=[];
    if(result.sent?.length){details.push('Berhasil: '+result.sent.join(', '));notify('Uji notifikasi terkirim via: '+result.sent.join(', '));}
    if(result.errors?.length){details.push('Periksa: '+result.errors.join('; '));notify(result.errors.join('; '),true);}
    $('emailTestResult').textContent=details.join(' · ')||'Tidak ada penyedia notifikasi aktif.';
    $('emailTestResult').hidden=false;
  }catch(e){notify(e.message,true)}
  finally{$('batchTestNotify').disabled=false}
});
$('batchBrowserPermission').addEventListener('click',async()=>{
  if(!('Notification' in window)){notify('Browser tidak mendukung notifikasi sistem.',true);return;}
  try{
    const perm=await Notification.requestPermission();
    $('batchBrowserPermission').textContent=perm==='granted'?'Notifikasi browser aktif':'Notifikasi browser tidak diizinkan';
  }catch{notify('Browser tidak mengizinkan pengaturan notifikasi.',true)}
});
if('Notification' in window && Notification.permission==='granted')$('batchBrowserPermission').textContent='Notifikasi browser aktif';
loadSavedBatches();renderBatchJobs();
setInterval(()=>{if(batchState.jobs.some(j=>!batchFinal.has(j.lastStatus)&&j.lastStatus!=='lost'))refreshBatches();},3500);
refreshBatches();
async function discoverLocalFolder(){
  try{
    const status=await fetchJson('/api/local-folder/status',{cache:'no-store'});
    if(!status.enabled){$('localFolderPanel').hidden=true;batchState.localFolderEnabled=false;return;}
    batchState.localFolderEnabled=true;
    $('localFolderPanel').hidden=false;
    $('localFolderAuto').textContent=status.auto_import?'· Otomatis aktif':'· Impor manual';
    $('localFolderInfo').textContent=`${status.folder} · ${status.available} PDF baru siap diimpor`;
    await pullLocalJobs();
  }catch{ $('localFolderPanel').hidden=true;batchState.localFolderEnabled=false; }
}
async function pullLocalJobs(){
  if(!batchState.localFolderEnabled)return;
  try{
    const result=await fetchJson('/api/local-folder/jobs',{headers:{'X-KitabMD-Local':'1'},cache:'no-store'});
    let added=false;
    for(const job of result.jobs||[]){
      if(!batchState.jobs.some(x=>x.id===job.id)){
        batchState.jobs.unshift({id:job.id,token:job.token,lastStatus:'queued',notified:false});added=true;
      }
    }
    if(added){batchState.jobs=batchState.jobs.slice(0,12);persistBatches();await refreshBatches();}
  }catch{/* Local-only endpoint may be disabled. */}
}
$('batchImportLocalFolder').addEventListener('click',async()=>{
  $('batchImportLocalFolder').disabled=true;
  try{
    const result=await fetchJson('/api/local-folder/import',{method:'POST',headers:{'X-KitabMD-Local':'1'}});
    if(result.files){notify(`${result.files} PDF dari folder laptop masuk antrean otomatis.`);await pullLocalJobs();await refreshBatches();}
    else notify(result.message||'Tidak ada PDF baru.');
    await discoverLocalFolder();
  }catch(e){notify(e.message,true)}
  finally{$('batchImportLocalFolder').disabled=false;}
});
setInterval(()=>{if(batchState.localFolderEnabled)discoverLocalFolder();},15000);
// Config may have finished before this script section; otherwise request it here.
(async function loadBatchConfig(){
  try{const cfg=state.config||await fetchJson('/api/config');state.config=cfg;configureBatchOptions(cfg);await discoverLocalFolder();}catch{}
})();
// The batch engine is selected independently above its own upload control.
