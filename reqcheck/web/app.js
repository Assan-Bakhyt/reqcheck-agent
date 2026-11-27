{
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtN = n => (n ?? 0).toLocaleString('ru');
const sec = ms => ms == null ? '' : (ms / 1000).toFixed(1).replace('.', ',') + ' с';
const smooth = () => matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};

const KIND = {ai: 'ИИ', code: 'код', mix: 'код + ИИ'};
const STEP_NO = {segment: 2, single: 4, set: 5, critic: 6, questions: 7, revise: 9};
const STEP_NAME = {segment: 'Нарезка', single: 'Каждое отдельно', set: 'Всё вместе', critic: 'Критик', questions: 'Вопросы', revise: 'Правки по ответам'};
const CRIT = ['необходимое','уместное','однозначное','полное','единичное','выполнимое','проверяемое','корректное','по шаблону'];
const CRIT_SHORT = ['Нб','Ум','Од','Пл','Ед','Вп','Пв','Кр','Шб'];
const MODE_HINT = {
  pipeline: 'Пайплайн: пять тематических проверок набора (противоречия, пропуски, термины, согласованность частей, приёмка).',
  hybrid: 'Гибрид (рекомендуем): команда из пяти экспертов проверяет набор после рецензентов: бизнес-аналитик, QA-инженер, системный архитектор, специалист по ИБ, методолог требований.'
};
const STATUS = {ok: 'ответ принят', cached: 'из кэша', error: 'сбой', invalid: 'невалидный JSON', running: 'в работе'};

let cfg = null, file = null, useSample = false, mode = 'hybrid', demo = false, model = '';
let jobId = null, job = null, view = 'steps', sel = 'load', pinned = false, tab = 'out', cache = {}, rendered = '', polling = false;
let calls = [], llmFilter = 'all', llmQuery = '', llmSel = null, llmFollow = true, recCache = {}, chatKey = '', chatN = null;
let answers = {};

/* ---------- запуск ---------- */
async function init() {
  try { cfg = await (await fetch('/api/config')).json(); } catch { cfg = {has_key: false, model: '', provider: '', presets: [], sample: false}; }
  demo = !cfg.has_key;
  model = store.get('rc.model', '') || cfg.model || '';
  $('#env').innerHTML = `<span>${esc(cfg.provider || '')}</span><span class="k ${cfg.has_key ? '' : 'bad'}">${cfg.has_key ? 'ключ найден' : 'нет ключа в .env'}</span>`;
  $('#foot').textContent = `ReqCheck ${cfg.agent || ''}. Отчёты лежат в папке reports, журналы прогонов в runs.`;
  if (!cfg.sample) $('#sample').hidden = true;
  buildMenu();
  opts();
  const last = sessionStorage.getItem('rc.job');
  if (last) {
    const r = await fetch(`/api/jobs/${last}`).catch(() => null);
    if (r && r.ok) startWatching(last, false);
  }
}

function presetFor(id) { return (cfg.presets || []).find(p => p.id === id); }
function buildMenu() {
  const list = [...(cfg.presets || [])];
  if (model && !presetFor(model)) list.unshift({id: model, name: 'Своя модель', note: 'из .env или введена вручную', price: ''});
  $('#ddMenu').innerHTML = list.map(p => `<button class="dd-opt" type="button" role="option" data-id="${esc(p.id)}" aria-selected="${p.id === model}">
      <b>${esc(p.name)}</b><span class="pr">${esc(p.price || '')}</span><small>${esc(p.note || '')} · <code>${esc(p.id)}</code></small></button>`).join('') +
    `<div class="dd-custom"><input id="ddInput" placeholder="другой ID, например qwen/qwen4-max" spellcheck="false"><button class="btn sm" type="button" id="ddApply">Выбрать</button></div>`;
  const p = presetFor(model);
  $('#ddName').textContent = p ? p.name : (model ? 'Своя модель' : 'не выбрана');
  $('#ddId').textContent = model;
}
function setModel(id) { model = id.trim(); store.set('rc.model', model); buildMenu(); closeMenu(); }
function closeMenu() { $('#ddMenu').hidden = true; $('#ddBtn').setAttribute('aria-expanded', 'false'); }
$('#ddBtn').addEventListener('click', () => {
  const open = $('#ddMenu').hidden;
  $('#ddMenu').hidden = !open; $('#ddBtn').setAttribute('aria-expanded', String(open));
  if (open) ($('#ddMenu .dd-opt[aria-selected=true]') || $('#ddMenu .dd-opt'))?.focus();
});
$('#ddMenu').addEventListener('click', e => {
  const o = e.target.closest('.dd-opt'); if (o) return setModel(o.dataset.id);
  if (e.target.id === 'ddApply' && $('#ddInput').value.trim()) setModel($('#ddInput').value);
});
$('#ddMenu').addEventListener('keydown', e => {
  if (e.key === 'Enter' && e.target.id === 'ddInput' && e.target.value.trim()) setModel(e.target.value);
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    const items = [...document.querySelectorAll('.dd-opt')]; const i = items.indexOf(document.activeElement);
    if (i >= 0) { e.preventDefault(); items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length].focus(); }
  }
});
document.addEventListener('click', e => { if (!e.target.closest('#dd')) closeMenu(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') { closeMenu(); $('#ddBtn').focus(); } });

function opts() {
  $('#mode').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', b.dataset.v === mode));
  $('#ai').querySelectorAll('button').forEach(b => {
    b.setAttribute('aria-pressed', (b.dataset.v === 'demo') === demo);
    if (b.dataset.v === 'real') b.disabled = !cfg.has_key;
  });
  $('#ddBtn').disabled = demo;
  $('#hint').textContent = !cfg.has_key ? 'Ключа нет: впишите LLM_API_KEY в файл .env и перезапустите. Пока доступен только демо-режим.'
    : demo ? 'Демо: фейковый «ИИ» на эвристиках, чтобы посмотреть интерфейс. Отчёт не для сдачи.'
    : MODE_HINT[mode] + ' Температура 0, ответы кэшируются: повтор того же файла бесплатный.';
  const d = $('#drop');
  d.classList.toggle('has', !!(file || useSample));
  $('#dropTitle').textContent = file ? file.name : useSample ? 'requirements.md, пример из кейса' : 'Перетащите файл с требованиями';
  $('#dropSub').textContent = file ? `${(file.size / 1024).toFixed(1)} КБ · нажмите, чтобы заменить` :
    useSample ? 'Документ организаторов · нажмите, чтобы выбрать свой' : 'PDF, DOCX, MD или TXT';
  $('#go').disabled = !(file || useSample) || polling;
  $('#go').textContent = polling ? 'Идёт проверка...' : 'Запустить проверку';
}
$('#mode').addEventListener('click', e => { const b = e.target.closest('button'); if (b) { mode = b.dataset.v; opts(); } });
$('#ai').addEventListener('click', e => { const b = e.target.closest('button'); if (b && !b.disabled) { demo = b.dataset.v === 'demo'; opts(); } });
$('#file').addEventListener('change', e => { if (e.target.files[0]) { file = e.target.files[0]; useSample = false; opts(); } });
$('#sample').addEventListener('click', () => { useSample = true; file = null; $('#file').value = ''; opts(); });
const drop = $('#drop');
drop.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); $('#file').click(); } });
['dragenter', 'dragover'].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.add('over'); }));
['dragleave', 'drop'].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.remove('over'); }));
drop.addEventListener('drop', e => { const f = e.dataTransfer.files[0]; if (f) { file = f; useSample = false; opts(); } });

$('#go').addEventListener('click', async () => {
  $('#launchErr').hidden = true;
  const fd = new FormData();
  if (file) fd.append('file', file); else fd.append('sample', 'true');
  fd.append('mode', mode); fd.append('demo', demo ? 'true' : 'false'); fd.append('model', demo ? '' : model);
  let r;
  try { r = await fetch('/api/run', {method: 'POST', body: fd}); } catch { return showErr('#launchErr', 'Сервер не отвечает. Он запущен?'); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) return showErr('#launchErr', data.detail || 'Не удалось запустить прогон');
  startWatching(data.id, true);
});
function showErr(s, msg) { const b = $(s); b.textContent = msg; b.hidden = false; }

function startWatching(id, scroll) {
  jobId = id; sessionStorage.setItem('rc.job', id);
  job = null; sel = 'load'; pinned = false; tab = 'out'; cache = {}; rendered = '';
  calls = []; llmSel = null; llmFollow = true; recCache = {}; chatKey = ''; llmFilter = 'all';
  answers = store.get('rc.ans.' + id, {});
  $('#run').hidden = false; $('#runErr').hidden = true;
  $('#steps').dataset.job = ''; $('#v-result').innerHTML = '';
  $('#views [data-v=result]').disabled = true;
  setView('steps');
  $('#llmJson').href = `/api/jobs/${id}/llm-export?fmt=json`;
  $('#llmMd').href = `/api/jobs/${id}/llm-export?fmt=md`;
  polling = true; opts();
  if (scroll) $('#run').scrollIntoView({behavior: smooth()});
  loop();
}

/* ---------- опрос ---------- */
async function loop() {
  try {
    const r = await fetch(`/api/jobs/${jobId}`);
    if (!r.ok) throw new Error((await r.json()).detail);
    job = await r.json();
  } catch (e) { polling = false; opts(); return showErr('#runErr', 'Связь с сервером потеряна: ' + e.message); }
  if (!pinned) {
    const running = [...job.steps].reverse().find(s => s.status === 'running');
    const last = [...job.steps].reverse().find(s => s.status === 'done' || s.status === 'error');
    sel = (running || last || job.steps[0]).key;
  }
  renderHead(); renderSteps();
  await Promise.all([renderDetail(), loadCalls()]);
  if (view === 'llm') await renderLLM();
  const finished = job.status === 'done' || job.status === 'error';
  if (finished) {
    polling = false; opts();
    if (job.status === 'done') {
      $('#views [data-v=result]').disabled = false;
      if (!$('#v-result').innerHTML) { renderResult(); if (view === 'steps') setView('result'); }
    } else showErr('#runErr', job.error + hintFor(job.error));
    return;
  }
  setTimeout(loop, 800);
}
function hintFor(err) {
  err = (err || '').toLowerCase();
  if (err.includes('ключ')) return '\nПроверьте LLM_API_KEY в файле .env и перезапустите run.bat.';
  if (err.includes('не найдена')) return '\nПроверьте ID модели на openrouter.ai/models и выберите другую в списке «Модель».';
  if (err.includes('баланс')) return '\nПополните баланс у провайдера или выберите модель дешевле.';
  return '';
}

function setView(v) {
  view = v;
  document.querySelectorAll('#views button').forEach(b => b.setAttribute('aria-selected', b.dataset.v === v));
  ['steps', 'llm', 'result'].forEach(k => { $('#v-' + k).hidden = k !== v; });
  if (v === 'llm') renderLLM();
}
$('#views').addEventListener('click', e => { const b = e.target.closest('button'); if (b && !b.disabled) setView(b.dataset.v); });

function renderHead() {
  $('#runTitle').textContent = job.doc_name;
  $('#runMeta').innerHTML = `<span>${job.mode === 'hybrid' ? 'гибрид' : 'пайплайн'}</span><span class="mono">${esc(job.model)}</span>` +
    (job.demo ? '<span>демо, не для сдачи</span>' : '') + `<span>${String(job.duration ?? 0).replace('.', ',')} с</span>`;
  const label = {running: 'Проверка идёт', done: 'Готово', error: 'Ошибка', queued: 'В очереди'}[job.status];
  $('#runStatus').innerHTML = `<span class="pill ${job.status}">${label}</span>`;
  $('#llmCnt').textContent = job.llm_calls || 0;
}

function renderSteps() {
  const box = $('#steps');
  if (box.dataset.job !== jobId) {
    box.dataset.job = jobId;
    box.innerHTML = job.steps.map((s, i) => `<li><button class="step" type="button" data-k="${s.key}">
      <span class="no">${i + 1}</span><span><b>${esc(s.title)}<em>${KIND[s.kind]}</em></b><small></small></span>
      <span class="bar" hidden><i></i></span></button></li>`).join('');
  }
  job.steps.forEach(s => {
    const b = box.querySelector(`[data-k="${s.key}"]`);
    const p = s.progress, pct = p && p.total ? Math.round(100 * p.done / p.total) : 0;
    const dur = s.duration != null && s.status !== 'pending' && s.status !== 'skipped' ? ` · ${String(s.duration).replace('.', ',')} с` : '';
    const line = s.status === 'running' ? (p ? `${p.done} из ${p.total}` : 'выполняется') + dur
      : s.status === 'done' ? s.summary + dur : s.status === 'error' ? 'ошибка' : s.status === 'skipped' ? 'пропущен' : 'ждёт';
    b.className = `step ${s.status}${s.key === sel ? ' sel' : ''}`;
    b.querySelector('small').textContent = line;
    const bar = b.querySelector('.bar');
    bar.hidden = !(s.status === 'running' && p);
    bar.firstElementChild.style.width = pct + '%';
  });
}
$('#steps').addEventListener('click', e => {
  const b = e.target.closest('.step'); if (!b) return;
  sel = b.dataset.k; pinned = true; rendered = '';
  renderSteps(); renderDetail();
});
$('#tabs').addEventListener('click', e => { const b = e.target.closest('.tab'); if (b) { tab = b.dataset.t; rendered = ''; renderDetail(); } });

async function renderDetail() {
  if (!job) return;
  const lite = job.steps.find(s => s.key === sel);
  const idx = job.steps.indexOf(lite);
  const ver = `${lite.status}|${lite.summary}`;
  if (lite.status !== 'pending' && (!cache[sel] || cache[sel].ver !== ver)) {
    try { cache[sel] = {ver, data: await (await fetch(`/api/jobs/${jobId}/steps/${sel}`)).json()}; } catch {}
  }
  const s = cache[sel] && cache[sel].ver === ver ? cache[sel].data : lite;
  const st = s.stats;
  const nCalls = calls.filter(c => c.step === s.key).length;
  $('#dh').innerHTML = `<h3>${idx + 1}. ${esc(s.title)}</h3><p class="role">${esc(s.role)}</p>
    <div class="stats"><span>${KIND[s.kind]}</span>${s.duration != null ? `<span><b>${String(s.duration).replace('.', ',')} с</b></span>` : ''}
    ${st ? `<span>запросов к ИИ <b>${st.calls + (st.failed || 0)}</b></span><span>из кэша <b>${st.cached}</b></span>${st.failed ? `<span class="bad">сбоев <b>${st.failed}</b></span>` : ''}<span>токенов <b>${fmtN(st.prompt_tokens + st.completion_tokens)}</b></span>${st.retries ? `<span>переспросов <b>${st.retries}</b></span>` : ''}` : ''}</div>`;
  const tabs = [['in', 'Вход'], ['out', 'Выход'], ...(s.kind !== 'code' ? [['llm', `Запросы к ИИ${nCalls ? ' · ' + nCalls : ''}`]] : []), ['json', 'JSON']];
  if (!tabs.some(t => t[0] === tab)) tab = 'out';
  $('#tabs').innerHTML = tabs.map(([k, n]) => `<button class="tab" type="button" role="tab" data-t="${k}" aria-selected="${k === tab}">${n}</button>`).join('');
  const key = `${sel}|${ver}|${tab}|${tab === 'llm' ? nCalls + calls.filter(c => c.step === s.key && c.status === 'running').length : ''}`;
  if (key === rendered) return;
  rendered = key;
  $('#db').innerHTML = body(s);
}

function body(s) {
  if (s.status === 'pending') return `<p class="empty">Шаг ещё не начался.</p>`;
  if (s.status === 'skipped') return `<p class="empty">Шаг пропущен: прогон остановился на ошибке.</p>`;
  if (tab === 'json') return `<pre class="code">${hl(JSON.stringify({input: s.input, output: s.output}, null, 1))}</pre>`;
  if (tab === 'llm') return stepCalls(s.key);
  if (tab === 'in') return (IN[s.key] || generic)(s.input || {}, s);
  if (s.status === 'running') return `<p class="empty">Шаг выполняется${s.progress ? `: ${s.progress.done} из ${s.progress.total}` : ''}. Вход уже на вкладке «Вход», живые запросы к модели на вкладке «Запросы к ИИ».</p>`;
  if (s.status === 'error') return `<div class="err block">${esc(s.error)}</div>`;
  return (OUT[s.key] || generic)(s.output || {}, s);
}
function stepCalls(step) {
  const list = calls.filter(c => c.step === step);
  if (!list.length) return `<p class="empty">На этом шаге запросов к модели ещё не было.</p>`;
  return `<div class="box"><table><thead><tr><th>#</th><th>Что проверяется</th><th>Статус</th><th>Время</th><th>Токены</th></tr></thead><tbody>${
    list.map(c => `<tr class="open-call" data-n="${c.n}" style="cursor:pointer"><td class="id">${c.n}</td><td>${esc(c.label || STEP_NAME[c.step])}</td>
      <td><span style="display:inline-flex;align-items:center;gap:6px"><span class="dot ${c.status}"></span>${STATUS[c.status] || c.status}</span></td>
      <td>${sec(c.ms)}</td><td>${fmtN(c.prompt_tokens)} / ${fmtN(c.completion_tokens)}</td></tr>`).join('')}</tbody></table></div>
    <p class="empty" style="padding:10px 0 0">Нажмите на строку, чтобы открыть переписку агента с моделью.</p>`;
}
$('#db').addEventListener('click', e => {
  const r = e.target.closest('.open-call'); if (!r) return;
  llmSel = +r.dataset.n; llmFollow = false; llmFilter = 'all'; setView('llm');
});

const generic = o => `<pre class="code">${hl(JSON.stringify(o, null, 1))}</pre>`;
const kv = rows => `<dl class="kv">${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>`;
const note = (t, cls = '') => `<div class="note ${cls}">${t}</div>`;
const sev = s => `<span class="sev ${esc(s)}">${esc(s)}</span>`;
const label = c => c.doc_id ? c.doc_id + (c.part ? ` (${c.part})` : '') : `нет (${c.assigned_id || '?'})`;

function textView(lines) {
  let last = null;
  return `<div class="tv">${lines.map(l => {
    let h = '';
    if (l.section && l.section !== last) { last = l.section; h = `<div class="tv-sec">${esc(l.section)}</div>`; }
    return h + `<div class="tv-l"><span>${l.n}</span><code>${esc(l.text)}</code></div>`;
  }).join('')}</div>`;
}
function numbered(str) {
  return `<div class="tv">${(str || '').split('\n').map(r => {
    const m = r.match(/^L(\d+) \| (.*)$/);
    return `<div class="tv-l"><span>${m ? m[1] : ''}</span><code>${esc(m ? m[2] : r)}</code></div>`;
  }).join('')}</div>`;
}
function cardsTable(cards) {
  return `<div class="box"><table><thead><tr><th>ID</th><th>В документе</th><th>Тип</th><th class="c">Стр.</th><th>Цитата</th></tr></thead><tbody>${
    cards.map(c => `<tr><td class="id">${esc(c.id)}</td><td class="id">${esc(label(c))}</td><td>${esc(c.type)}</td><td class="c">${c.line}</td>
    <td class="q">${esc(c.quote)}${c.quote_verified ? '' : ' <span class="bad">(не найдено дословно)</span>'}</td></tr>`).join('')}</tbody></table></div>`;
}
function fcard(f) {
  const id = f.id || f.fid;
  const src = f.sources ? f.sources.join(', ') : (f.source || '');
  return `<div class="fc"><div class="fh"><span class="fid">${esc(id)}</span>${sev(f.severity)}<span>${esc((f.criteria && f.criteria.length ? f.criteria : [f.criterion]).filter(Boolean).join(', '))}</span><span>${esc(src)}</span>
    <span>${esc((f.req_ids || []).join(', ') || 'документ')}${f.lines && f.lines.length ? ' · стр. ' + f.lines.slice(0, 8).join(', ') : ''}</span></div>
    ${f.title ? `<div class="ttl">${esc(f.title)}</div>` : ''}
    ${(f.quotes || []).slice(0, 2).map(q => `<q>${esc(q)}</q>`).join('')}
    <p>${esc(f.problem)}</p>${f.fix ? `<p class="fx"><b>Исправить.</b> ${esc(f.fix)}</p>` : ''}
    ${f.from_fids && f.from_fids.length > 1 ? `<p style="font-size:12px;color:var(--mute)">склеено из ${esc(f.from_fids.join(' + '))}</p>` : ''}</div>`;
}
const flist = (arr, empty = 'Ничего не найдено.') => arr && arr.length ? `<div class="fl">${arr.map(fcard).join('')}</div>` : `<p class="empty">${empty}</p>`;
function hintsTable(h) {
  if (!h || !h.length) return `<p class="empty">Подсказок нет.</p>`;
  return `<div class="box"><table><thead><tr><th>Карточка</th><th>Слово</th><th class="c">Стр.</th><th>Зачем</th></tr></thead><tbody>${
    h.map(x => `<tr><td class="id">${esc(x.req_id)}</td><td><b>${esc(x.word)}</b></td><td class="c">${x.line}</td><td class="q">${esc(x.note)}</td></tr>`).join('')}</tbody></table></div>`;
}

const IN = {
  load: i => kv([['Файл', i.file], ['Формат', i.format], ['Размер', `${i.size_kb} КБ`]]) +
    note('Python читает файл (PyMuPDF для PDF, python-docx для DOCX) и нумерует строки. ИИ не нужен.'),
  segment: i => note(`Документ режется по заголовкам на фрагменты, фрагменты уходят в ИИ параллельно. Всего ${fmtN(i.chars)} символов, строки в формате <span class="mono">L&lt;номер&gt; | текст</span>.`) + numbered(i.numbered_text),
  lint: i => note(`Правила проверяют цитаты ${i.cards} карточек и весь текст документа.`) +
    `<div class="rules">${Object.entries(i.rules || {}).map(([k, v]) => `<div><b>${esc(k)}</b><ul>${v.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>`).join('')}</div>`,
  single: i => note(`На каждую из ${i.cards} карточек отдельный запрос, по ${i.workers} параллельно. В запросе весь документ для контекста, карточка, подсказки линтера и 9 критериев.`) +
    `<h4>Критерии ISO/IEC/IEEE 29148, п. 5.2.5</h4>${kv((i.criteria || []).map(c => [c.about, c.name]))}` +
    `<h4>Подсказки линтера (${(i.hints || []).length})</h4>` + hintsTable(i.hints),
  set: i => note(`${esc(i.mode)}. Шаг ждёт окончания шага 4: на вход весь документ, ${i.cards} карточек и ${i.known_findings} уже найденных замечаний, чтобы эксперты не повторяли их и искали проблемы между пунктами. Эксперты работают параллельно, каждый в своей зоне.`) +
    `<div class="tasks wide">${(i.tasks || []).map(t => `<div><b>${esc(t.name)}</b><span style="white-space:pre-line">${esc(t.focus)}</span></div>`).join('')}</div>`,
  critic: i => note(`${(i.findings || []).length} сырых находок от шагов 3, 4 и 5. Среди них дубли и, возможно, выдуманные цитаты.`) +
    `<div class="box"><table><thead><tr><th>fid</th><th>Кто нашёл</th><th>Требования</th><th>Критичность</th><th>Проблема</th></tr></thead><tbody>${
      (i.findings || []).map(f => `<tr><td class="id">${esc(f.fid)}</td><td>${esc(f.source)}</td><td class="id">${esc((f.req_ids || []).join(', ') || 'документ')}</td><td>${sev(f.severity)}</td><td class="q">${esc(f.problem)}</td></tr>`).join('')}</tbody></table></div>`,
  questions: i => note('Аналитик получает подтверждённые замечания и кандидатов в пробелы. Пробел: тема относится к документу, но код не нашёл про неё ни слова.') +
    `<h4>Чек-лист пробелов</h4><div class="check">${(i.checklist || []).map(c => `<div class="${c.gap ? 'gap' : c.applies ? '' : 'na'}">${esc(c.topic)}<small>${c.gap ? 'пробел' : c.applies ? 'есть: «' + esc(c.found) + '…»' : 'не относится'}</small></div>`).join('')}</div>` +
    `<h4>Подтверждённые замечания (${(i.confirmed || []).length})</h4><div class="fl">${(i.confirmed || []).map(f => `<div class="fc"><div class="fh"><span class="fid">${esc(f.id)}</span>${sev(f.severity)}<span style="color:var(--ink)">${esc(f.title)}</span></div></div>`).join('')}</div>`,
  report: i => kv([['Карточек', i.cards], ['Подтверждённых замечаний', i.confirmed], ['Вопросов', i.questions], ['Шаблоны', i.template]]) +
    note('ИИ здесь не нужен: код раскладывает результаты по шаблону отчёта из ТЗ кейса.'),
};
const OUT = {
  load: o => kv([['Заголовок', o.title], ['Строк всего', o.lines_total], ['Строк с текстом', o.nonempty]]) + textView(o.lines || []),
  segment: o => note(`Код поставил номера REQ по порядку и проверил каждую цитату в тексте.${o.unverified ? ` ${o.unverified} цитат не нашлись дословно.` : ' Все цитаты найдены.'}`, o.unverified ? 'warn' : '') + cardsTable(o.cards || []),
  lint: o => `<h4>Замечания (сразу к критику)</h4>` + flist(o.findings) + `<h4>Подсказки для ИИ (на шаг 4)</h4>` + hintsTable(o.hints),
  single: o => {
    const rows = o.results || [];
    return note('Ответ модели по каждой карточке: ✕ критерий нарушен, · выполнен. В отчёт пойдут только замечания, которые пропустит критик.') +
      `<div class="box"><table><thead><tr><th>Карточка</th>${CRIT.map((c, i) => `<th class="c" title="${c}">${CRIT_SHORT[i]}</th>`).join('')}<th>Подсказки линтера</th><th>Замечания</th></tr></thead><tbody>${
      rows.map(r => `<tr><td class="id">${esc(r.req_id)}</td>${CRIT.map(c => { const v = r.criteria[c]; return `<td class="c">${v === false ? '<span class="bad">✕</span>' : v === true ? '<span class="na">·</span>' : '<span class="na">?</span>'}</td>`; }).join('')}
      <td>${(r.hints_resolved || []).map(h => `${esc(h.word)}: ${h.is_defect ? '<span class="bad">дефект</span>' : '<span class="ok">норма</span>'}`).join('<br>') || (r.error ? `<span class="bad">${esc(r.error)}</span>` : '')}</td>
      <td class="id">${esc((r.finding_fids || []).join(', '))}</td></tr>`).join('')}</tbody></table></div>` +
      `<h4>Замечания (${(o.findings || []).length})</h4>` + flist(o.findings);
  },
  set: o => `<div class="tasks">${(o.tasks || []).map(t => `<div><b>${esc(t.check)}</b>${t.error ? `<span class="bad">ошибка: ${esc(t.error)}</span>` : `найдено: ${t.finding_fids.length}`}</div>`).join('')}</div>` +
    `<h4>Замечания к набору</h4>` + flist(o.findings, 'Проблем на уровне набора не найдено.'),
  critic: o => {
    const ql = o.quote_log || [];
    return kv([['Пришло находок', o.input_count], ['Подтверждено', (o.confirmed || []).length], ['Отсеяно', (o.dropped || []).length], ['Склеено групп', (o.merges || []).length], ['ИИ разобрал пачек', `${o.llm_batches ?? '?'} из ${o.batches ?? '?'}`]]) +
      ((o.warnings || []).length ? note(o.warnings.map(esc).join('<br>'), 'warn') : '') +
      `<h4>Подтверждённые (пойдут в отчёт)</h4>` + flist(o.confirmed) +
      `<h4>Отсеяно</h4>` + ((o.dropped || []).length ? `<div class="fl">${o.dropped.map(d => `<div class="fc dropped"><div class="fh"><span class="fid">${esc(d.fid)}</span><span>${esc(d.source)}</span></div><p>${esc(d.problem)}</p><p class="fx"><b>Причина.</b> ${esc(d.reason)}</p></div>`).join('')}</div>` : '<p class="empty">Ничего не отсеяно.</p>') +
      `<h4>Проверка цитат кодом (${ql.length})</h4><div class="box"><table><thead><tr><th>fid</th><th>Цитата от проверяющего</th><th>Итог</th><th class="c">Стр.</th></tr></thead><tbody>${
        ql.map(q => `<tr><td class="id">${esc(q.fid)}</td><td class="q">«${esc(q.quote)}»${q.fixed_to ? `<br>исправлено на «${esc(q.fixed_to)}»` : ''}</td><td>${q.found ? '<span class="ok">найдена</span>' : '<span class="bad">нет в документе</span>'}</td><td class="c">${q.line ?? ''}</td></tr>`).join('')}</tbody></table></div>`;
  },
  questions: o => (o.error ? note('ИИ не ответил, вопросы собраны запасным способом из замечаний и чек-листа: ' + esc(o.error), 'warn') : '') +
    ((o.questions || []).length ? `<div class="qs">${o.questions.map(q => qcard(q, false)).join('')}</div>` : '<p class="empty">Вопросов нет.</p>'),
  report: o => `<div class="verdict ${o.verdict.level}"><b>${esc(o.verdict.label)}</b><p>${esc(o.verdict.reason)}</p></div><div style="height:16px"></div>` +
    kv(Object.entries(o.files || {}).map(([k, v]) => [k.toUpperCase(), v])),
};

/* ---------- журнал запросов к ИИ ---------- */
async function loadCalls() {
  try {
    const d = await (await fetch(`/api/jobs/${jobId}/llm`)).json();
    calls = d.items || [];
  } catch {}
  if (llmFollow && calls.length) {
    const running = calls.filter(c => c.status === 'running');
    llmSel = (running[running.length - 1] || calls[calls.length - 1]).n;
  }
}
function filteredCalls() {
  const q = llmQuery.trim().toLowerCase();
  return calls.filter(c => (llmFilter === 'all' || c.step === llmFilter) &&
    (!q || `${c.n} ${c.label} ${c.agent} ${STEP_NAME[c.step]} ${c.status}`.toLowerCase().includes(q)));
}
async function renderLLM() {
  if (!jobId) return;
  const counts = {};
  calls.forEach(c => { counts[c.step] = (counts[c.step] || 0) + 1; });
  const chips = [['all', 'Все', calls.length], ...Object.keys(STEP_NAME).filter(k => counts[k]).map(k => [k, `${STEP_NO[k]}. ${STEP_NAME[k]}`, counts[k]])];
  $('#llmFilter').innerHTML = chips.map(([k, n, c]) => `<button type="button" data-f="${k}" aria-pressed="${llmFilter === k}">${esc(n)}<span>${c}</span></button>`).join('');
  const list = filteredCalls();
  const box = $('#calls');
  const top = box.scrollTop;
  box.innerHTML = list.length ? list.map(c => `<button class="call${c.n === llmSel ? ' sel' : ''}" type="button" data-n="${c.n}">
      <div class="l1"><span class="dot ${c.status}"></span><span class="lab">${esc(c.label || STEP_NAME[c.step])}</span><span class="n">#${c.n}</span></div>
      <div class="l2"><span>${STEP_NO[c.step] ? STEP_NO[c.step] + '. ' : ''}${esc(c.agent)}</span><span>${c.status === 'running' ? 'ждёт ответ' : STATUS[c.status]}</span><span>${sec(c.ms)}</span></div></button>`).join('')
    : `<p class="empty" style="padding:16px">${calls.length ? 'Ничего не найдено.' : 'Запросов к модели пока нет.'}</p>`;
  box.scrollTop = top;
  if (llmFollow) box.querySelector('.call.sel')?.scrollIntoView({block: 'nearest'});
  await renderChat();
}
$('#llmFilter').addEventListener('click', e => { const b = e.target.closest('button'); if (b) { llmFilter = b.dataset.f; renderLLM(); } });
$('#llmSearch').addEventListener('input', e => { llmQuery = e.target.value; renderLLM(); });
$('#calls').addEventListener('click', e => {
  const b = e.target.closest('.call'); if (!b) return;
  llmSel = +b.dataset.n; llmFollow = false; renderLLM();
});

async function renderChat() {
  const brief = calls.find(c => c.n === llmSel);
  if (!brief) { $('#chat').innerHTML = `<p class="empty">Выберите запрос слева.</p>`; chatKey = ''; return; }
  const key = `${brief.n}|${brief.status}|${brief.turns}|${brief.events}`;
  if (key === chatKey) return;
  let rec = recCache[brief.n];
  if (!rec || rec.status === 'running' || rec.messages.length !== brief.turns || rec.events.length !== brief.events) {
    try { rec = await (await fetch(`/api/jobs/${jobId}/llm/${brief.n}`)).json(); } catch { return; }
    if (rec.status !== 'running') recCache[brief.n] = rec;
  }
  chatKey = key;
  const p = rec.params || {};
  const params = Object.entries(p).map(([k, v]) => `${k}=${v}`).join(', ');
  let html = `<div class="chat-h"><div><h3>#${rec.n} · ${esc(rec.label || STEP_NAME[rec.step])}</h3>
    <p>Шаг ${STEP_NO[rec.step] || '?'} · ${esc(rec.agent)} → <code>${esc(rec.model)}</code></p>
    <p>${esc(rec.t)} · ${rec.status === 'running' ? 'ждёт ответ' : STATUS[rec.status] + ' · ' + sec(rec.ms)} · токены ${fmtN(rec.prompt_tokens)} / ${fmtN(rec.completion_tokens)} · лимит ${fmtN(rec.max_tokens)}${params ? ' · ' + esc(params) : ''}</p></div>
    <button class="btn sm" type="button" id="recDl">Скачать</button></div>`;
  const evAt = {};
  (rec.events || []).forEach(e => { (evAt[e.at ?? 2] = evAt[e.at ?? 2] || []).push(e); });
  const evHtml = at => (evAt[at] || []).map(e => `<div class="ev">${esc(e.t)} · ${esc(e.text)}</div>`).join('');
  rec.messages.forEach((m, i) => {
    if (m.role === 'system') {
      html += `<div class="msg sys"><div class="who">Инструкция агента (system)</div><div class="bub"><details class="fold"><summary>Системный промпт шага · ${fmtN(m.content.length)} символов</summary><pre>${esc(m.content)}</pre></details></div></div>`;
    } else if (m.role === 'user') {
      const first = i === 1;
      html += `<div class="msg agent"><div class="who">${first ? `Агент: ${esc(rec.agent)} → модель` : 'Агент: переспрос'}</div><div class="bub">${userParts(m.content)}</div></div>`;
    } else {
      html += `<div class="msg model"><div class="who">Модель: ${esc(rec.model)}</div><div class="bub">${answerView(m.content)}</div></div>`;
    }
    html += evHtml(i + 1);
  });
  if (rec.status === 'running') html += `<div class="msg model"><div class="who">Модель: ${esc(rec.model)}</div><div class="bub"><span class="typing"><i></i><i></i><i></i></span></div></div>`;
  if (rec.error) html += `<div class="ev bad">${esc(rec.error)}</div>`;
  const chat = $('#chat');
  const keep = chat.scrollTop, same = chatN === rec.n;
  chat.innerHTML = html;
  chat.scrollTop = same ? keep : 0;
  chatN = rec.n;
  $('#recDl').addEventListener('click', () => download(`llm-${jobId}-${rec.n}.json`, JSON.stringify(rec, null, 1), 'application/json'));
}
function userParts(text) {
  const parts = text.split('\n=====\n');
  return parts.map(p => {
    const firstLine = p.split('\n')[0];
    const lines = p.split('\n').length;
    if (p.length > 1500) {
      const name = /^ДОКУМЕНТ/i.test(firstLine) || /^Документ:/.test(firstLine) ? `Документ · ${fmtN(lines)} строк` : `${firstLine.slice(0, 80)} · ${fmtN(lines)} строк`;
      return `<div class="part"><details class="fold"><summary>${esc(name)}</summary><pre>${esc(p)}</pre></details></div>`;
    }
    return `<div class="part"><pre>${esc(p)}</pre></div>`;
  }).join('');
}
function answerView(raw) {
  let t = raw.trim().replace(/^```(?:json)?\s*/, '').replace(/\s*```$/, '');
  try { return `<pre>${hl(JSON.stringify(JSON.parse(t), null, 1))}</pre>`; } catch { return `<pre>${esc(raw)}</pre>`; }
}
function hl(json) {
  return esc(json).replace(/(&quot;(?:\\.|[^&\\]|&(?!quot;))*&quot;)(\s*:)?|\b(true|false|null)\b|-?\b\d+(?:\.\d+)?\b/g,
    (m, s, colon, b) => s ? (colon ? `<span class="jk">${s}</span>${colon}` : `<span class="js">${s}</span>`) : b ? `<span class="jb">${m}</span>` : `<span class="jn">${m}</span>`);
}
function download(name, text, type) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], {type: type + ';charset=utf-8'}));
  a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

/* ---------- результат ---------- */
function qcard(q, interactive) {
  const a = answers[q.id] || {};
  const opts = [...(q.options || []), 'Другое'];
  return `<div class="qcard" data-q="${esc(q.id)}"><div class="qh"><span class="id">${esc(q.id)}</span>${sev(q.severity)}<span class="kind">${q.kind === 'пробел' ? 'пробел' : 'дефект'}</span>${q.topic ? `<span>${esc(q.topic)}</span>` : ''}${(q.to || []).length ? `<span>${esc(q.to.join(', '))}</span>` : ''}${(q.req_ids || []).length ? `<span>${esc(q.req_ids.join(', '))}</span>` : ''}</div>
    <h5>${esc(q.text)}</h5>
    <div class="opts-q">${opts.map((o, i) => `<button type="button" data-i="${i}" aria-pressed="${interactive && a.opt === i}"${interactive ? '' : ' disabled'}>${esc(o)}</button>`).join('')}</div>
    ${interactive && a.opt === opts.length - 1 ? `<input class="other" placeholder="Ваш ответ" value="${esc(a.other || '')}">` : ''}
    ${q.why ? `<p class="why">${esc(q.why)}</p>` : ''}</div>`;
}
let questions = [];
async function renderResult() {
  const r = job.result, s = r.summary, v = r.verdict;
  const base = `/api/jobs/${jobId}/file`;
  try { questions = ((await (await fetch(`/api/jobs/${jobId}/steps/questions`)).json()).output || {}).questions || []; } catch { questions = []; }
  $('#v-result').innerHTML = `<div class="verdict ${v.level}"><b>${esc(v.label)}</b><p>${esc(v.reason)}</p></div>
    <div class="nums"><div><b>${s.requirements}</b><span>требований</span></div><div><b>${s.findings}</b><span>нарушений</span></div>
    <div class="c"><b>${s.by_severity['критичная']}</b><span>критичных</span></div><div class="h"><b>${s.by_severity['высокая']}</b><span>высоких</span></div>
    <div><b>${s.questions}</b><span>вопросов автору</span></div></div>
    <div class="actions">
      <a class="btn pri" href="${base}/html" target="_blank" rel="noopener">Открыть отчёт</a>
      <a class="btn" href="${base}/md?download=1">report.md</a><a class="btn" href="${base}/html?download=1">report.html</a>
      <a class="btn" href="${base}/json?download=1">report.json</a><a class="btn" href="/api/jobs/${jobId}/llm-export?fmt=json">Журнал ИИ</a>
    </div>
    ${job.demo ? '<div class="note warn" style="margin-top:16px">Это демо-отчёт без настоящего ИИ. Для сдачи запустите с моделью.</div>' : ''}
    ${(r.warnings || []).length ? `<div class="note warn" style="margin-top:16px"><b>Прогон неполный.</b><br>${r.warnings.map(esc).join('<br>')}</div>` : ''}
    <div class="res-sec"><h3>Вопросы автору документа</h3><p class="lead">Выберите ответы: их можно скачать и отправить автору ТЗ.</p>
      <div class="qs" id="qs">${questions.map(q => qcard(q, true)).join('') || '<p class="empty">Вопросов нет.</p>'}</div>
      ${questions.length ? `<div class="ans-bar"><button class="btn" type="button" id="ansDl">Скачать ответы .md</button><button class="btn" type="button" id="ansCopy">Скопировать</button><span id="ansInfo"></span></div>` : ''}</div>
${questions.length ? `<div class="res-sec"><h3>Переписать требования по ответам</h3><p class="lead">Агент возьмёт ваши ответы и предложит новые формулировки затронутых требований: было из документа дословно, стало только на основе ответов.</p>
      <div class="ans-bar" style="margin-top:0"><button class="btn pri" type="button" id="revBtn">Переписать требования</button><span id="revInfo"></span></div><div id="rev"></div></div>` : ''}
    <details class="more"><summary>Отчёт на этой странице</summary><div class="frame"><iframe src="${base}/html" title="Отчёт" loading="lazy"></iframe></div></details>`;
  updateAnsInfo();
  $('#revBtn')?.addEventListener('click', runRevise);
  $('#ansDl')?.addEventListener('click', () => download(`answers-${jobId}.md`, answersMd(), 'text/markdown'));
  $('#ansCopy')?.addEventListener('click', async () => { try { await navigator.clipboard.writeText(answersMd()); $('#ansInfo').textContent = 'Скопировано'; } catch {} });
}
$('#v-result').addEventListener('click', e => {
  const b = e.target.closest('.opts-q button'); if (!b || b.disabled) return;
  const card = b.closest('.qcard'), id = card.dataset.q, q = questions.find(x => x.id === id);
  const i = +b.dataset.i;
  answers[id] = answers[id]?.opt === i ? {} : {opt: i, other: answers[id]?.other || ''};
  store.set('rc.ans.' + jobId, answers);
  card.outerHTML = qcard(q, true);
  document.querySelector(`.qcard[data-q="${CSS.escape(id)}"] .other`)?.focus();
  updateAnsInfo();
});
$('#v-result').addEventListener('input', e => {
  if (!e.target.classList.contains('other')) return;
  const id = e.target.closest('.qcard').dataset.q;
  answers[id] = {...(answers[id] || {}), other: e.target.value};
  store.set('rc.ans.' + jobId, answers);
});
function updateAnsInfo() {
  const n = questions.filter(q => answers[q.id] && answers[q.id].opt != null).length;
  if ($('#ansInfo')) $('#ansInfo').textContent = `Отвечено ${n} из ${questions.length}`;
}
function answerTexts() {
  const out = {};
  questions.forEach(q => {
    const a = answers[q.id] || {}, opts = [...(q.options || []), 'Другое'];
    if (a.opt == null) return;
    out[q.id] = a.opt === opts.length - 1 ? (a.other || '').trim() : opts[a.opt];
  });
  Object.keys(out).forEach(k => { if (!out[k]) delete out[k]; });
  return out;
}
async function runRevise() {
  const ans = answerTexts();
  if (!Object.keys(ans).length) { $('#revInfo').textContent = 'Сначала выберите ответы хотя бы на один вопрос.'; return; }
  const btn = $('#revBtn');
  btn.disabled = true; btn.textContent = 'Агент переписывает...';
  $('#revInfo').textContent = `Ответов: ${Object.keys(ans).length}. Обычно это занимает 20-60 секунд.`;
  try {
    const r = await fetch(`/api/jobs/${jobId}/revise`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({answers: ans})});
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || 'ошибка');
    $('#revInfo').innerHTML = d.items.length ? `Правок: ${d.items.length}. <a href="${d.file}">Скачать .md</a>` : 'Модель не предложила правок по этим ответам.';
    $('#rev').innerHTML = `<div class="revs">${d.items.map(it => `<div class="rev">
      <div class="qh"><span class="id">${it.req_id ? esc(it.req_id) : 'новое'}</span><span>${it.req_id ? esc(it.label) + (it.line ? ' · стр. ' + it.line : '') : 'раздел «' + esc(it.section || 'уточнить') + '»'}</span>
      ${it.closes.length ? `<span>закрывает ${esc(it.closes.join(', '))}</span>` : ''}${it.questions.length ? `<span>по ответам ${esc(it.questions.join(', '))}</span>` : ''}</div>
      ${it.before ? `<p class="was"><b>Было</b>${esc(it.before)}</p>` : ''}<p class="now"><b>Стало</b>${esc(it.after)}</p>
      ${it.note ? `<p class="why">${esc(it.note)}</p>` : ''}</div>`).join('')}</div>`;
    loadCalls();
  } catch (e) {
    $('#revInfo').textContent = 'Не получилось: ' + e.message;
  } finally {
    btn.disabled = false; btn.textContent = 'Переписать требования';
  }
}
function answersMd() {
  const lines = [`# Ответы на вопросы по документу «${job.doc_name}»`, ''];
  questions.forEach(q => {
    const a = answers[q.id] || {}, opts = [...(q.options || []), 'Другое'];
    const ans = a.opt == null ? 'нет ответа' : a.opt === opts.length - 1 ? `Другое: ${a.other || '...'}` : opts[a.opt];
    lines.push(`**${q.id}.** ${q.text}`, `Ответ: ${ans}`, '');
  });
  return lines.join('\n');
}

init();
}
